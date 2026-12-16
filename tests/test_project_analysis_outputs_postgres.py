"""Shared project publication and bounded readers against real PostgreSQL."""

import asyncio
import gzip
import json
import uuid
from copy import deepcopy

import pytest

from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from business_api.read_models import InvalidReadModelCursor, ReadModelUnavailable
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_bulk_publication_reads_shared_directories_once(postgres_dsn, monkeypatch):
    from business_api.postgres_read_models import PostgresReadModelProvider

    calls = []
    reader = PostgresReadModelProvider._contract_ledger_page
    identity_queries = []
    fetchall = PostgresReadModelProvider._fetchall

    def counted(self, **kwargs):
        calls.append(kwargs.get("project_ids"))
        return reader(self, **kwargs)

    monkeypatch.setattr(PostgresReadModelProvider, "_contract_ledger_page", counted)

    def counted_identities(self, sql, params):
        if "count(distinct (leaf.source_key, leaf.record_key))" in sql:
            identity_queries.append(sql)
        return fetchall(self, sql, params)

    monkeypatch.setattr(PostgresReadModelProvider, "_fetchall", counted_identities)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                   "values('local','bulk-empty','Empty')")
                await _show_fixture_projects_in_cost_summary(conn)
                await conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name,contract_amount) "
                                   "values('bulk-a','local','project-1','First',100),"
                                   "('bulk-b','local','bulk-empty','Second',50)")
                async with conn.cursor() as cur:
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex,
                                                         "project_ids": ["project-1", "bulk-empty"]})
                    await cur.execute("select count(*) as count from business_project_analysis_heads "
                                      "where project_id in ('project-1','bulk-empty')")
                    assert (await cur.fetchone())["count"] == 2
                    await cur.execute("select project_id,revision,payload_gzip from business_project_runtime_snapshots")
                    snapshots = await cur.fetchall()
                    choices = {row["project_id"]: {entry["id"] for entry in json.loads(gzip.decompress(row["payload_gzip"]))["presentation_context"]
                               ["candidate_sources"]["contract_ledger"]["entries"]} for row in snapshots}
                    assert choices == {"project-1": {"bulk-a"}, "bulk-empty": {"bulk-b"}}
                    for row in snapshots:
                        identity = json.loads(gzip.decompress(row["payload_gzip"]))["presentation_context"]["native"]["scope_status_summary"]
                        assert identity["flow_count"] == (2 if row["project_id"] == "project-1" else 0)
                        assert identity["flow_projection_revision"] == str(row["revision"])
        finally:
            await repository._pool.close()

    _run_async(scenario())
    assert len(calls) == 1, "one publication must not repeat its shared contract directory read per project"
    assert len(identity_queries) == 1, "one publication must count its physical workflows in one query"


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
@pytest.mark.parametrize("canonical", [False, True])
@pytest.mark.parametrize("failure", ["directory_bytes", "later_preparation", "later_publication"])
def test_full_shared_preparation_preserves_facts_and_rolls_back_every_output(postgres_dsn, monkeypatch, failure, canonical):
    import business_api.project_analysis_outputs as outputs
    import business_api.project_facts_publication as facts
    import business_api.project_rollup_jobs as rollups
    from business_api.postgres_read_models import PostgresReadModelProvider

    if canonical:
        monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")
    else:
        monkeypatch.delenv("BUSINESS_SCALAR_EDIT_MODE", raising=False)

    tables = ("business_project_financial_seals", "business_project_financial_versions",
        "business_project_financial_presentations", "business_project_financial_publications",
        "business_project_financial_heads", "business_project_rollup_outputs", "business_project_analysis_heads",
        "business_project_runtime_snapshots", "business_projection_revisions")
    async def read_outputs(repository):
        async with repository._pool.connection() as conn:
            return {table: (await (await conn.execute(
                f"select coalesce(jsonb_agg(to_jsonb(t) order by to_jsonb(t)::text),'[]'::jsonb) as rows from {table} t"
            )).fetchone())["rows"] for table in tables}

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                   "values('local','shared-a','A'),('local','shared-b','B')")
                await _show_fixture_projects_in_cost_summary(conn)
                async with conn.cursor() as cur:
                    await outputs.rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
            before = await read_outputs(repository)
            compact, publish = facts.compact_prepared_facts, outputs.publish_project_analysis
            prepare, publish_rollup = facts.prepare_project_facts, rollups.publish_prepared_project_rollup
            candidates = facts.prepare_publication_candidates
            coverage = PostgresReadModelProvider.project_input_coverage
            identities = PostgresReadModelProvider.publication_flow_identities
            prepared_projects, published_projects = [], []
            inputs, expected_packets = {}, {}
            failure_enabled = True
            projects = ["project-1", "shared-a", "shared-b"]

            async def captured_candidates(*args, **kwargs):
                inputs["candidates"] = await candidates(*args, **kwargs)
                return inputs["candidates"]

            def captured_coverage(*args, **kwargs):
                inputs["coverage"] = coverage(*args, **kwargs)
                return inputs["coverage"]

            def captured_identities(*args, **kwargs):
                inputs["identities"] = identities(*args, **kwargs)
                return inputs["identities"]

            async def checked_rollup(cur, job, prepared):
                # Recreate the old all-prepare-before-publish ordering only as
                # this small oracle. Every later streamed packet must match its
                # complete pre-publication facts, including generated_at.
                for project_id in projects:
                    expected_packets[project_id] = await prepare(cur, org_id="local", project_id=project_id,
                        financial_values=prepared.values_by_project[project_id], source_coverage=inputs["coverage"],
                        financial_changed=prepared.financial_changed, candidate_inputs=inputs["candidates"],
                        flow_identity=inputs["identities"][project_id])
                result = await publish_rollup(cur, job, prepared)
                from business_api.analysis_projections import _metadata

                after = await outputs._build_with_transaction_reader(cur, lambda fetchall:
                    _metadata(fetchall, org_id="local", view_key="cost_code", project_ids=("project-1",),
                              prepared_project_revision=1))
                assert after["generated_at"] != expected_packets["project-1"]["facts"]["presentation_context"]["native"]["generated_at"]
                return result

            async def checked_prepare(*args, project_id, **kwargs):
                if failure_enabled and failure == "later_preparation" and published_projects:
                    raise RuntimeError("injected later full preparation failure")
                result = await prepare(*args, project_id=project_id, **kwargs)
                assert result == expected_packets[project_id]
                return result

            def checked_compact(packet, **kwargs):
                expected = facts.bind_project_facts(deepcopy(expected_packets[packet["facts"]["project_id"]]), revision=10,
                    directory=deepcopy(kwargs["directory"]), include_size=True)
                result = compact(packet, **kwargs)
                assert facts.bind_project_facts(result, revision=10, include_size=True) == expected
                assert result.directory_gzip is kwargs["directory_gzip"]
                prepared_projects.append(packet["facts"]["project_id"])
                if failure_enabled and failure == "directory_bytes":
                    result.directory_gzip = b"changed after preparation"
                return result

            async def checked_publish(*args, project_id, **kwargs):
                if failure_enabled and failure == "later_publication" and published_projects:
                    raise RuntimeError("injected later full publication failure")
                result = await publish(*args, project_id=project_id, **kwargs)
                published_projects.append(project_id)
                return result

            with monkeypatch.context() as patch:
                patch.setattr(facts, "compact_prepared_facts", checked_compact)
                patch.setattr(facts, "prepare_project_facts", checked_prepare)
                patch.setattr(facts, "prepare_publication_candidates", captured_candidates)
                patch.setattr(PostgresReadModelProvider, "project_input_coverage", captured_coverage)
                patch.setattr(PostgresReadModelProvider, "publication_flow_identities", captured_identities)
                patch.setattr(rollups, "publish_prepared_project_rollup", checked_rollup)
                patch.setattr(outputs, "publish_project_analysis", checked_publish)
                error = ReadModelUnavailable if failure == "directory_bytes" else RuntimeError
                message = "shared directory" if failure == "directory_bytes" else "later full"
                with pytest.raises(error, match=message):
                    async with repository._pool.connection() as conn:
                        async with conn.cursor() as cur:
                            await outputs.rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
                assert prepared_projects == projects[:2 if failure == "later_publication" else 1]
                assert len(published_projects) == (0 if failure == "directory_bytes" else 1)
                assert await read_outputs(repository) == before, "financial versions, pointers and earlier facts must all roll back"
                failure_enabled = False
                prepared_projects.clear()
                published_projects.clear()
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        result = await outputs.rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
                        await cur.execute("select project_id,payload_gzip,content_hash from business_project_runtime_snapshots "
                                          "where revision=%s", (result.output_revision,))
                        rows = await cur.fetchall()
            assert prepared_projects == published_projects == projects
            assert {row["project_id"] for row in rows} == set(projects)
            from costflow.services.project_facts import decode_project_facts
            for row in rows:
                packet, _, _ = decode_project_facts(gzip.decompress(row["payload_gzip"]), expected_hash=row["content_hash"],
                    expected_org_id="local", expected_project_id=row["project_id"])
                assert {project["project_id"] for project in packet["scope"]["project_master_rows"]} == set(projects)
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_source_coverage_is_shared_only_within_one_publication(postgres_dsn, monkeypatch):
    from business_api.postgres_read_models import PostgresReadModelProvider

    coverage_queries = []
    original_iter_rows = PostgresReadModelProvider._iter_rows

    def measured_iter_rows(self, statement, parameters, **kwargs):
        if "/* project_input_coverage */" in statement:
            coverage_queries.append(self._org_id)
        return original_iter_rows(self, statement, parameters, **kwargs)

    monkeypatch.setattr(PostgresReadModelProvider, "_iter_rows", measured_iter_rows)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                   "values('local','coverage-peer','Coverage peer')")
                await _show_fixture_projects_in_cost_summary(conn)
            for generation in (1, 2):
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex,
                                                             "project_ids": ["project-1", "coverage-peer"]})
                        await cur.execute("select project_id,count(*) as views from business_project_runtime_snapshots "
                                          "where revision=(select max(revision) from business_project_analysis_heads) "
                                          "group by project_id order by project_id")
                        rows = await cur.fetchall()
                        assert {row["project_id"]: row["views"] for row in rows} == {"coverage-peer": 1, "project-1": 1}
                assert len(coverage_queries) == generation, "each independent publication must verify sources once"
            async with repository._pool.connection() as conn:
                heads_before = await (await conn.execute("select project_id,revision,manifest from business_project_analysis_heads "
                                                        "order by project_id")).fetchall()
                await conn.execute("insert into business_source_snapshot_manifests"
                                   "(source_key,revision,content_hash,row_count,source_batch_id) "
                                   "values('unprojected-source',1,%s,1,'unprojected-batch')", ("a" * 64,))
            with pytest.raises(ReadModelUnavailable):
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex,
                                                             "project_ids": ["project-1", "coverage-peer"]})
            async with repository._pool.connection() as conn:
                heads_after = await (await conn.execute("select project_id,revision,manifest from business_project_analysis_heads "
                                                       "order by project_id")).fetchall()
            assert heads_after == heads_before, "a new uncovered source must not reuse prior successful coverage"
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_supplier_amount_includes_off_process_cost_without_inventing_a_flow():
    from business_api.project_analysis_outputs import build_subject_supplier_rows

    flows = [
        {"source_key": "payment_lark", "record_key": "one", "vendor_name": "A", "split_amount": 20},
        {"source_key": "payment_lark", "record_key": "one", "vendor_name": "A", "split_amount": 30},
        {"is_off_process": True, "row_id": "manual-a", "vendor_name": "A", "split_amount": 10},
        {"is_off_process": True, "row_id": "manual-b", "vendor_name": "B", "split_amount": 15},
    ]
    rows = {row["values"]["vendor_name"]: row["values"] for row in build_subject_supplier_rows({"flows": flows}, [])}
    assert (rows["A"]["split_amount"], rows["A"]["flow_count"]) == (60, 1)
    assert (rows["B"]["split_amount"], rows["B"]["flow_count"]) == (15, 0)


async def _show_fixture_projects_in_cost_summary(connection, *project_ids):
    """Mark fixture projects as participating before testing their financial publications."""
    await connection.execute(
        "insert into cloud_project_profile(org_id, project_id, show_in_cost_summary) "
        "select org_id, project_id, 'yes' from cloud_project_master "
        "where org_id='local' and coalesce(is_deleted,0)=0 "
        "and (%s::text[] = '{}' or project_id=any(%s::text[])) on conflict do nothing",
        (list(project_ids), list(project_ids)),
    )


async def _seed(repository, *, seed_profile=True):
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            if seed_profile:
                await _show_fixture_projects_in_cost_summary(cur, "project-1")
            await cur.execute("update cloud_project_master set project_name='Published project',revision=revision+1 where project_id='project-1'")
            await cur.execute("insert into cloud_cost_code_dict(org_id,code,description,level) values"
                              "('local','01-00-0000','General',1),('local','01-01-0000','Labor',2),('local','01-01-0010','Labor',3)")
            await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local','A','Recipient A'),('local','B','Recipient B')")
            for index, amount in ((1, 50), (2, 20)):
                await cur.execute("insert into source_transactions(source_key,record_key,request_no,payee,amount,flow_type,status) "
                                  "values('ramp',%s,'2026083101',%s,%s,'Ramp','Approved')",
                                  (f"published-{index}", "Recipient A" if index == 1 else "Recipient B", str(amount)))
                await cur.execute("insert into business_vendor_resolution_rows(org_id,source_key,record_key,record_id,"
                                  "recognized_vendor_id,recognized_vendor_name,recognized_vendor_state,output_revision,flow_output_revision) "
                                  "values('local','ramp',%s,%s,%s,%s,'confirmed',1,1)",
                                  (f"published-{index}", index + 900, "A" if index == 1 else "B", "Recipient A" if index == 1 else "Recipient B"))
                for split_index in range(2 if index == 1 else 1):
                    await cur.execute("insert into business_flow_projection_leaf_rows(org_id,source_key,record_key,record_id,row_id,"
                        "level,sort_order,is_leaf,recognized_project_id,recognized_project_name,recognized_project_state,"
                        "recognized_cost_code,recognized_cost_code_state,cost_code,split_amount,output_revision) "
                        "values('local','ramp',%s,%s,%s,0,%s,true,'project-1','Published project','confirmed',"
                        "'01-01-0010','confirmed','01-01-0010',%s,1)",
                        (f"published-{index}", index + 900, f"published-{index}-{split_index}", split_index,
                         amount / 2 if index == 1 else amount))
            parent_id = uuid.uuid4()
            await cur.execute("insert into cloud_off_process_cost(id,off_process_cost_id,org_id,project_id,project_name,"
                              "cost_code,amount,payee,pay_date,include_in_dynamic) values"
                              "('cost',%s,'local','project-1','Published project','01-01-0010','50','Recipient C','2026-08-31','yes')",
                              (parent_id,))
            await cur.execute("insert into cloud_off_process_payments(org_id,off_process_cost_id,amount,paid_at,idempotency_key) "
                              "values('local',%s,20,'2026-08-31','paid'),('local',%s,-5,'2026-08-31','refund')",
                              (parent_id, parent_id))
            await cur.execute("insert into business_flow_projection_outputs(output_revision,detail_rows,rollup_rows,leaf_rows) values(1,2,2,3)")
            await cur.execute("update business_projection_revisions set revision=1 where projection_key='flow'")
            await cur.execute("insert into business_contract_rollup_outputs(output_revision,job_id,job_type,row_count) "
                              "values(1,'contract-output','recalculate_contract_rollups',0)")
            await cur.execute("insert into business_projection_revisions(projection_key,revision) values('contract_rollup',1) "
                              "on conflict(projection_key) do update set revision=excluded.revision")
            await _seal_source_inputs(cur)


async def _seal_source_inputs(cur):
    """Give the fixture the same source hashes and vendor bindings as its worker."""
    from business_api.authority_jobs import fingerprint_source_rows
    from business_api.vendor_supplier_jobs import (
        VENDOR_RECOGNITION_SCHEMA_VERSION,
        _effective_vendor_match_key,
    )

    await fingerprint_source_rows(cur, {"job_id": uuid.uuid4().hex, "source_key": "ramp"})
    await cur.execute("select resolution.source_key,resolution.record_key,resolution.recognized_vendor_name,"
                      "source.payee,source.source_batch_id from business_vendor_resolution_rows resolution "
                      "join source_transactions source using(source_key,record_key) where resolution.org_id='local'")
    for row in await cur.fetchall():
        await cur.execute(
            "update business_vendor_resolution_rows set raw_payee=%s,effective_match_key=%s,"
            "recognition_schema_version=%s,source_batch_id=%s where org_id='local' and source_key=%s and record_key=%s",
            (row["payee"], _effective_vendor_match_key(row["recognized_vendor_name"], row["payee"]),
             VENDOR_RECOGNITION_SCHEMA_VERSION, row["source_batch_id"], row["source_key"], row["record_key"]),
        )


def _read(dsn, *, missing_publication=False, **kwargs):
    from psycopg import Connection
    from psycopg.rows import dict_row

    from business_api.postgres_read_models import PostgresReadModelProvider

    queries = []
    with Connection.connect(dsn, row_factory=dict_row) as conn:
        def fetchall(sql, params):
            queries.append(sql)
            if len(queries) == 1:
                assert "business_project_analysis_" in sql
            else:
                assert missing_publication and len(queries) == 2
                assert "business_compute_jobs" in sql and "cloud_project_master" in sql
                assert params == ("local", ["project-1"])
            return conn.execute(sql, params).fetchall()

        provider = PostgresReadModelProvider(dsn)
        provider._fetchall = fetchall  # Preserve the real psycopg JSONB bytes' scalar types.
        try:
            result = provider.analysis_projection(project_ids=("project-1",), max_limit=1000, **kwargs)
        finally:
            assert len(queries) == (2 if missing_publication else 1), (
                "one immutable bundle supplies every view; only a missing bundle reads pending work"
            )
    return result


async def _stored_publication(repository):
    """Inspect persisted data while the public reader correctly reports pending."""
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select head.revision,head.manifest,snapshot.payload_gzip as facts "
                              "from business_project_analysis_heads head join business_project_runtime_snapshots snapshot "
                              "using(org_id,project_id,revision) where head.project_id='project-1' "
                              "and snapshot.view_key='project_facts'")
            row = dict(await cur.fetchone())
            row["facts"] = json.loads(gzip.decompress(row["facts"]))["scope"]["facts"]
            return row


def test_project_publishes_subject_supplier_fee_and_payment_once_with_atomic_failure(postgres_dsn):
    _run_async(_publication(postgres_dsn))


def test_ledger_only_reimport_publishes_changed_comparisons_without_rebuilding_flow(postgres_dsn):
    _run_async(_ledger_publication(postgres_dsn))


@pytest.mark.parametrize("terminal", ["dead", "cancelled", "cancelling", "last_attempt"])
def test_same_ledger_reimport_recovers_a_terminal_publication(postgres_dsn, terminal, monkeypatch):
    _run_async(_ledger_publication(postgres_dsn, terminal=terminal, monkeypatch=monkeypatch))


async def _ledger_publication(dsn, *, terminal=None, monkeypatch=None, keep_open=False, ramp_decision=False):
    from dataclasses import asdict

    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, UserContext
    from costflow.services.financial_ledger import MATCHED, MISMATCH, RULE_VERSION, PaymentLine

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    user = UserContext(user_id="ledger-editor", role="super_admin", project_ids=["project-1"])
    line = PaymentLine(str(uuid.uuid4()), "Payments", 3, "-50", flow_no="2026083101",
                       payee="Recipient A", payment_date="2026-08-31", ledger_type="Ramp" if ramp_decision else "")
    selected_group = None

    async def publish(amount, source_row, prior=False):
        nonlocal selected_group
        payload = {"project_id": "project-1", "rule_version": RULE_VERSION, "currency": "USD", "currency_confirmed": True, "mode": "complete",
                   "lines": [{**asdict(line), "raw_amount": amount, "row_number": source_row}],
                   "prior_links": {line.line_id: line.line_id} if prior else {}}
        preview = await repository.preview_financial_ledger(payload, user=user)
        if ramp_decision:
            if selected_group is None:
                selected_group = next(item["group_ids"][0] for item in preview["comparisons"] if line.line_id in item["line_ids"])
            preview = await repository.preview_financial_ledger(
                {**preview["request"], "decisions": {line.line_id: selected_group}}, user=user)
        assert not preview["blocked"]
        body = MutationDryRunRequest(operation="upsert", entity_type="financial_ledger", entity_id="project-1",
                                    expected_revision=preview["revision"], base_revision=preview["revision"],
                                    client_mutation_id=uuid.uuid4().hex,
                                    payload={**preview["request"], "preview_hash": preview["preview_hash"]})
        result = await repository.commit_mutation(body, user=user,
            impact=ImpactGraph().resolve("upsert", "financial_ledger"),
            operation_id=body.client_mutation_id, diagnostics_id="ledger-publication")
        assert not result.authoritative["financial_changed"]
        return result

    async def run_publication(result):
        from business_api.compute_projection_jobs import run_compute_projection_jobs

        assert [job.job_type for job in result.queued_jobs] == ["recalculate_project_rollups"]
        async with repository._pool.connection() as conn:
            run = await run_compute_projection_jobs(conn, target_job_id=result.queued_jobs[0].job_id,
                                                    worker_id="ledger-publication-test", max_jobs=1)
            assert len(run.items) == 1 and run.items[0].status == "succeeded", run

    first = await publish("-50", 3)
    if terminal:
        from business_api.compute_projection_jobs import run_compute_projection_jobs

        old_job_id = first.queued_jobs[0].job_id
        old_lease = uuid.uuid4().hex
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                if terminal == "cancelled":
                    await cur.execute("update business_compute_jobs set status='cancelled',finished_at=now() where job_id=%s",
                                      (old_job_id,))
                elif terminal == "cancelling":
                    await cur.execute("update business_compute_jobs set status='running',lease_token=%s,lease_expires_at=now()+interval '1 minute' "
                                      "where job_id=%s", (old_lease, old_job_id))
                else:
                    await cur.execute("update business_compute_jobs set max_attempts=1 where job_id=%s", (old_job_id,))
            if terminal == "dead":
                async def fail_publication(cur, job):
                    raise RuntimeError("simulated publication failure")

                await conn.commit()
                failed = await run_compute_projection_jobs(conn, target_job_id=old_job_id, max_jobs=1,
                    handlers={"recalculate_project_rollups": fail_publication}, worker_id="failed-publication-test")
                assert len(failed.items) == 1 and failed.items[0].status == "dead"
        if terminal == "cancelling":
            cancelled = await repository.cancel_compute_job(old_job_id, user=user)
            assert cancelled.status == "running"
        if terminal == "last_attempt":
            from business_api import project_facts_publication as facts

            captured, release = asyncio.Event(), asyncio.Event()
            original = facts.prepare_project_facts

            async def pause_after_capture(*args, **kwargs):
                value = await original(*args, **kwargs)
                if not captured.is_set():
                    captured.set()
                    await asyncio.wait_for(release.wait(), 5)
                    raise RuntimeError("simulated last-attempt publication failure")
                return value

            async def old_worker():
                async with repository._pool.connection() as conn:
                    return await run_compute_projection_jobs(conn, target_job_id=old_job_id, max_jobs=1,
                                                              worker_id="last-attempt-test")

            monkeypatch.setattr(facts, "prepare_project_facts", pause_after_capture)
            task = asyncio.create_task(old_worker())
            retry = None
            try:
                await asyncio.wait_for(captured.wait(), 5)
                retry = asyncio.create_task(publish("-50", 3, prior=True))
            finally:
                release.set()
                old = await asyncio.wait_for(task, 10)
                monkeypatch.setattr(facts, "prepare_project_facts", original)
            assert old.items[0].status == "dead"
            first = await asyncio.wait_for(retry, 10)
        else:
            first = await publish("-50", 3, prior=True)
            if terminal == "cancelling":
                from business_api.job_control import PostgresJobRuntimeControl

                # The replacement may queue before the old worker acknowledges
                # cancellation, but it must wait for that real safe boundary.
                await PostgresJobRuntimeControl(repository._pool).finalize_cancelled(
                    {"job_id": old_job_id, "lease_token": old_lease})
        assert len(first.queued_jobs) == 1 and first.queued_jobs[0].job_id != old_job_id
    await run_publication(first)
    initial = await asyncio.to_thread(_read, dsn, view_key="cost_code")
    annotations = [row["values"]["ledger_comparison"] for row in initial["rows"]
                   if row["values"].get("record_key") == "published-1"]
    assert len(annotations) == 2 and all(item["status"] == MATCHED for item in annotations)

    persisted_before = await _stored_publication(repository)
    second = await publish("-45", 40, prior=True)
    # A failed later publication cannot expose some newly calculated views.
    with pytest.raises(RuntimeError, match="abort publication"):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await rebuild_project_analysis(cur, second.queued_jobs[0].model_dump())
                raise RuntimeError("abort publication")
    assert await _stored_publication(repository) == persisted_before
    with pytest.raises(ReadModelUnavailable, match="awaiting publication"):
        await asyncio.to_thread(_read, dsn, view_key="cost_code")
    await run_publication(second)
    current = await asyncio.to_thread(_read, dsn, view_key="cost_code")
    annotations = [row["values"]["ledger_comparison"] for row in current["rows"]
                   if row["values"].get("record_key") == "published-1"]
    assert len(annotations) == 2 and all(item["status"] == MISMATCH for item in annotations)
    assert all(item["ledger_amount"] == "45.00" and item["flow_amount"] == "50.00"
               and item["line_refs"][0]["row_number"] == 40 for item in annotations)
    assert current["projection_revision"] != initial["projection_revision"]
    for view in ("supplier", "fee_category", "payment"):
        assert (await asyncio.to_thread(_read, dsn, view_key=view))["projection_revision"] == current["projection_revision"]
    third = await publish("-45", 40, prior=True)
    assert not third.queued_jobs  # An identical comparison needs no calculation.
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select revision from business_projection_revisions where projection_key='flow'")
            assert (await cur.fetchone())["revision"] == 1
            await cur.execute("select amount from source_transactions order by record_key")
            assert [row["amount"] for row in await cur.fetchall()] == ["50", "20"]
            await cur.execute("select count(*) as count from cloud_off_process_cost")
            assert (await cur.fetchone())["count"] == 1  # Only the unrelated seeded manual cost.
    if not keep_open:
        await repository._pool.close()
    return repository, user, line


def test_new_flow_generation_refreshes_saved_ledger_without_another_import(postgres_dsn, monkeypatch):
    _run_async(_ledger_freshness(postgres_dsn, monkeypatch))


def test_new_flow_generation_requires_reconfirmation_of_saved_ramp_decision(postgres_dsn, monkeypatch):
    _run_async(_ledger_freshness(postgres_dsn, monkeypatch, ramp_decision=True))


async def _ledger_freshness(dsn, monkeypatch, *, ramp_decision=False):
    from business_api import ledger_comparison_refresh as refresh
    from business_api.dependency_scopes import lock_global_scope

    repository, _user, _line = await _ledger_publication(dsn, keep_open=True, ramp_decision=ramp_decision)

    async def ledger_input():
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select revision,updated_at,ledger_lines from business_financial_ledgers where project_id='project-1'")
                return dict(await cur.fetchone())

    before = await ledger_input()
    # This is a new authoritative source/Flow publication, not another ledger
    # import. The fixture preserves its source/leaf/vendor generation contract.
    for revision, amount, status in ((2, 55, "amount_mismatch"), (3, 45, "matched")):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                # Direct fixture source/vendor writes participate in the same
                # generation protocol as production import/master writers.
                await lock_global_scope(cur)
                await cur.execute("update source_transactions set amount=%s,revision=revision+1 where record_key='published-1'", (str(amount),))
                await cur.execute("update business_flow_projection_leaf_rows set split_amount=%s where record_key='published-1'", (amount / 2,))
                await cur.execute("update business_flow_projection_leaf_rows set output_revision=%s", (revision,))
                await cur.execute("update business_vendor_resolution_rows set output_revision=%s,flow_output_revision=%s", (revision, revision))
                if ramp_decision and revision == 3:
                    # Same readable recipient and now equal amount, but a new
                    # canonical vendor means the old selected group no longer
                    # exists. Its replacement still needs visible confirmation.
                    await cur.execute("update cloud_vendor_master set is_deleted=1,revision=revision+1 where vendor_id='A'")
                    await cur.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local','A2','Recipient A')")
                    await cur.execute("update business_vendor_resolution_rows set recognized_vendor_id='A2' where record_key='published-1'")
                await cur.execute("insert into business_flow_projection_outputs(output_revision,detail_rows,rollup_rows,leaf_rows) values(%s,2,2,3)", (revision,))
                await cur.execute("update business_projection_revisions set revision=%s where projection_key='flow'", (revision,))
                await _seal_source_inputs(cur)
                await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
        current = await asyncio.to_thread(_read, dsn, view_key="cost_code")
        annotations = [row["values"]["ledger_comparison"] for row in current["rows"]
                       if row["values"].get("record_key") == "published-1"]
        assert len(annotations) == 2
        if ramp_decision:
            assert all(item["status"] == "pending_confirmation" and item["reason"] == "selected_candidate_is_stale"
                       for item in annotations)
        else:
            assert all(item["status"] == status for item in annotations)
            assert all(item["ledger_amount"] == "45.00" and item["flow_amount"] == f"{amount}.00" for item in annotations)
        for view in ("supplier", "fee_category", "payment"):
            assert (await asyncio.to_thread(_read, dsn, view_key=view))["projection_revision"] == current["projection_revision"]
        assert await ledger_input() == before

    async def unexpected_flow_read(*args, **kwargs):
        raise AssertionError("unrelated project profile input must not rebuild ledger comparisons")

    monkeypatch.setattr(refresh, "load_flow_comparison_context", unexpected_flow_read)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("update cloud_project_profile set latest_progress='Framing',revision=revision+1 "
                              "where org_id='local' and project_id='project-1'")
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    assert await ledger_input() == before
    await repository._pool.close()


async def _publication(dsn):
    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
            await cur.execute("select manifest from business_project_analysis_heads where project_id='project-1'")
            manifest = (await cur.fetchone())["manifest"]
            assert set(manifest["views"]) == {"cost_code", "cost_summary_detail", "fee_category", "supplier", "payment"}
    supplier = await asyncio.to_thread(_read, dsn, view_key="supplier", limit=1)
    first = supplier
    rows = []
    while True:
        rows.extend(supplier["rows"])
        if not supplier["has_more"]:
            break
        supplier = await asyncio.to_thread(_read, dsn, view_key="supplier", limit=1, cursor=supplier["next_cursor"])
    assert sum(row["values"]["split_amount"] for row in rows) == 120
    assert rows[0]["values"]["flow_count"] == 1  # Two subject splits, one flow.
    assert next(row["values"] for row in rows if row["values"]["vendor_name"] == "Recipient C")["flow_count"] == 0
    payment = await asyncio.to_thread(_read, dsn, view_key="payment")
    assert sum(row["values"]["payment_amount"] for row in payment["rows"]) == 85
    subject = await asyncio.to_thread(_read, dsn, view_key="cost_code", limit=1000)
    fee = await asyncio.to_thread(_read, dsn, view_key="fee_category", limit=1000)
    assert subject["projection_revision"] == fee["projection_revision"] == payment["projection_revision"] == supplier["projection_revision"]
    assert subject["rows"] and fee["rows"]
    assert subject["contract_links"]["projection_revision"] == subject["projection_revision"]
    assert payment["widget_payload"]["incurred_total_by_project"]["project-1"] == 120
    await asyncio.to_thread(_api_read, dsn, first)
    # A later failure after building/writing all views cannot move the head.
    with pytest.raises(RuntimeError, match="later job failure"):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
                raise RuntimeError("later job failure")
    assert (await asyncio.to_thread(_read, dsn, view_key="supplier", limit=1)) == first
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    with pytest.raises(InvalidReadModelCursor):
        await asyncio.to_thread(_read, dsn, view_key="supplier", cursor=first["next_cursor"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select payload_gzip from business_project_runtime_snapshots "
                "where project_id='project-1' and revision=(select revision from business_project_analysis_heads where project_id='project-1')")
            tampered = json.loads(gzip.decompress((await cur.fetchone())["payload_gzip"]))
            tampered["leaves"][0]["split_amount"] = 999
            await cur.execute("update business_project_runtime_snapshots set payload_gzip=%s "
                "where project_id='project-1' and revision=(select revision from business_project_analysis_heads where project_id='project-1')",
                (gzip.compress(json.dumps(tampered).encode()),))
    with pytest.raises(ReadModelUnavailable, match="hash.*manifest"):
        await asyncio.to_thread(_read, dsn, view_key="supplier")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
            await cur.execute("select count(distinct revision) as generations from business_project_runtime_snapshots")
            assert (await cur.fetchone())["generations"] == 2
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("delete from business_project_runtime_snapshots where view_key='project_facts' "
                              "and revision=(select revision from business_project_analysis_heads where project_id='project-1')")
    with pytest.raises(ReadModelUnavailable, match="awaiting publication"):
        await asyncio.to_thread(_read, dsn, view_key="supplier", missing_publication=True)
    await repository._pool.close()


def test_foreign_flow_change_republishes_ledger_project_and_preserves_existing_cost(postgres_dsn):
    _run_async(_foreign_ledger_change(postgres_dsn))


async def _foreign_ledger_change(dsn):
    from dataclasses import asdict

    from business_api.dependency_scopes import lock_global_scope
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, UserContext
    from costflow.services.financial_ledger import RULE_VERSION, PaymentLine

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    user = UserContext(user_id="ledger-editor", role="super_admin")
    line = PaymentLine(str(uuid.uuid4()), "Payments", 8, "-50", flow_no="999",
                       payee="Recipient A", payment_date="2026-08-31", raw_cost_code="01-01-0010")
    preview = await repository.preview_financial_ledger(
        {"project_id": "project-1", "rule_version": RULE_VERSION, "currency": "USD", "currency_confirmed": True, "mode": "complete", "lines": [asdict(line)]}, user=user)
    assert not preview["blocked"], preview
    body = MutationDryRunRequest(operation="upsert", entity_type="financial_ledger", entity_id="project-1",
        base_revision=preview["revision"], client_mutation_id=uuid.uuid4().hex,
        payload={**preview["request"], "preview_hash": preview["preview_hash"]})
    await repository.commit_mutation(body, user=user, impact=ImpactGraph().resolve("upsert", "financial_ledger"),
                                     operation_id=body.client_mutation_id, diagnostics_id="foreign-ledger")
    publication = await repository.run_queued_compute_jobs(max_jobs=10)
    assert publication.items and all(item.status == "succeeded" for item in publication.items), publication
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Foreign project')")
            await _show_fixture_projects_in_cost_summary(cur)
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1", "project-2"]})
            await cur.execute("select cost_id from business_financial_ledger_links where line_id=%s", (line.line_id,))
            cost_id = (await cur.fetchone())["cost_id"]
            await cur.execute("select to_jsonb(cost) as value from cloud_off_process_cost cost where id=%s", (cost_id,))
            cost_before = (await cur.fetchone())["value"]
    old = await asyncio.to_thread(_read, dsn, view_key="cost_code")

    for revision, project_id, project_name, expected in (
        (2, "project-2", "Foreign project", "other_project"),
        (3, "project-1", "Published project", "pending_confirmation"),
    ):
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await lock_global_scope(cur)
                await cur.execute("update source_transactions set request_no='999',revision=revision+1 where record_key='published-1'")
                await cur.execute("update business_flow_projection_leaf_rows set recognized_project_id=%s,recognized_project_name=%s "
                                  "where record_key='published-1'", (project_id, project_name))
                await cur.execute("update business_flow_projection_leaf_rows set output_revision=%s", (revision,))
                await cur.execute("update business_vendor_resolution_rows set output_revision=%s,flow_output_revision=%s", (revision, revision))
                await cur.execute("insert into business_flow_projection_outputs(output_revision,detail_rows,rollup_rows,leaf_rows) values(%s,2,2,3)", (revision,))
                await cur.execute("update business_projection_revisions set revision=%s where projection_key='flow'", (revision,))
                await _seal_source_inputs(cur)
                # Only project 2 is requested in the first change. Its new flow
                # also changes the meaning of project 1's saved payment.
                await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex,
                    "job_type": "recalculate_project_rollups", "project_ids": [project_id],
                    "request_scope": {"candidate_change": True}})
                await cur.execute("select to_jsonb(cost) as value from cloud_off_process_cost cost where id=%s", (cost_id,))
                assert (await cur.fetchone())["value"] == cost_before
                await cur.execute("select count(*) as count from cloud_off_process_cost")
                assert (await cur.fetchone())["count"] == 2
        current = await asyncio.to_thread(_read, dsn, view_key="cost_code")
        assert current["projection_revision"] != old["projection_revision"]
        values = next(row["values"] for row in current["rows"] if row["values"].get("off_process_id") == cost_id)
        annotation = values["ledger_comparison"]
        assert annotation["status"] == expected
        assert annotation["line_refs"][0]["row_number"] == 8
        if expected == "other_project":
            assert annotation["project_names"] == ["Foreign project"]
        else:
            assert annotation["reason"] == "existing_cost_requires_review"
        for view in ("supplier", "fee_category", "payment"):
            assert (await asyncio.to_thread(_read, dsn, view_key=view))["projection_revision"] == current["projection_revision"]
        old = current
    await repository._pool.close()


def test_vendor_master_change_reaches_published_project_through_real_worker(postgres_dsn):
    _run_async(_vendor_worker(postgres_dsn))


def test_summary_detail_republishes_area_with_subject_revision(postgres_dsn):
    _run_async(_summary_detail_area(postgres_dsn))


async def _summary_detail_area(dsn):
    from business_api.models import UserContext
    from tests.test_master_edit_history_postgres import _commit

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    before = await asyncio.to_thread(_read, dsn, view_key="cost_summary_detail")
    assert before["rows"][0]["values"]["csd_cost"] == 120
    assert before["rows"][0]["values"]["csd_living_cost"] is None
    result = await _commit(repository, UserContext(user_id="alice", role="super_admin"), "project_profile", "project-1",
                           payload={"field_key": "main_living_area", "new_value": 100})
    assert result.queued_jobs
    terminal = await repository.run_queued_compute_jobs(max_jobs=10)
    assert terminal.items and all(item.status == "succeeded" for item in terminal.items), terminal.model_dump()
    after = await asyncio.to_thread(_read, dsn, view_key="cost_summary_detail")
    assert after["projection_revision"] != before["projection_revision"]
    subject = await asyncio.to_thread(_read, dsn, view_key="cost_code")
    assert after["projection_revision"] == subject["projection_revision"]
    assert after["rows"][0]["values"]["csd_cost"] == 120
    assert after["rows"][0]["values"]["csd_living_cost"] == 1.2
    assert after["rows"][0]["values"]["csd_building_cost"] == 1.2
    await repository._pool.close()


async def _vendor_worker(dsn):
    from business_api.models import UserContext
    from tests.test_master_edit_history_postgres import _commit

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    before = await asyncio.to_thread(_read, dsn, view_key="supplier")
    result = await _commit(repository, UserContext(user_id="alice", role="super_admin"), "vendor_master", "A", revision=0,
                           payload={"field_key": "vendor_scope_of_work", "new_value": "Updated vendor scope"})
    assert [job.job_type for job in result.queued_jobs] == ["rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_contract_rollups", "recalculate_project_rollups"]
    terminal = await repository.run_queued_compute_jobs(max_jobs=4)
    assert len(terminal.items) == 4 and all(item.status == "succeeded" for item in terminal.items), terminal.model_dump()
    after = await asyncio.to_thread(_read, dsn, view_key="supplier")
    assert after["projection_revision"] != before["projection_revision"]
    assert next(row["values"] for row in after["rows"] if row["values"]["vendor_id"] == "A")["vendor_scope_of_work"] == "Updated vendor scope"
    subject = await asyncio.to_thread(_read, dsn, view_key="cost_code")
    assert subject["projection_revision"] == after["projection_revision"]
    await repository._pool.close()


@pytest.mark.parametrize("has_sources", [False, True])
def test_dictionary_change_publishes_even_without_changed_flows_and_only_once(postgres_dsn, has_sources):
    _run_async(_dictionary_worker(postgres_dsn, has_sources))


async def _dictionary_worker(dsn, has_sources):
    from business_api.models import UserContext
    from tests.test_master_edit_history_postgres import _commit

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository, seed_profile=False)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                               "values('local','project-1','yes')")
            if not has_sources:
                await cur.execute("delete from business_flow_projection_leaf_rows")
                await cur.execute("delete from business_vendor_resolution_rows")
                await cur.execute("update source_transactions set is_deleted=1,revision=revision+1,deleted_at=now()")
                await cur.execute("update business_flow_projection_outputs set detail_rows=0,rollup_rows=0,leaf_rows=0")
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    before = await asyncio.to_thread(_read, dsn, view_key="cost_code")
    result = await _commit(repository, UserContext(user_id="alice", role="super_admin"), "cost_code_dict", "01-01-0010", revision=1,
                           payload={"field_key": "description", "new_value": "Updated subject description"})
    assert [job.job_type for job in result.queued_jobs] == ["scan_cost_code_projection_changes", "recalculate_project_rollups"]
    terminal = await repository.run_queued_compute_jobs(max_jobs=3)
    assert len(terminal.items) == 2 and all(item.status == "succeeded" for item in terminal.items), terminal.model_dump()
    after = await asyncio.to_thread(_read, dsn, view_key="cost_code")
    assert after["projection_revision"] != before["projection_revision"]
    assert any(row["values"].get("cost_code_description") == "Updated subject description" for row in after["rows"])
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select changed_records from business_cost_code_projection_scan_outputs")
            assert (await cur.fetchone())["changed_records"] == (2 if has_sources else 0)
            await cur.execute("select count(*) as count from business_compute_jobs where job_type='recalculate_project_rollups'")
            assert (await cur.fetchone())["count"] == 1
    await repository._pool.close()


def _api_read(dsn, expected):
    from fastapi.testclient import TestClient

    from business_api import create_app
    from business_api.config import Settings
    from business_api.postgres_read_models import PostgresReadModelProvider
    from tests.test_analysis_projection_read_model import _Auth, _headers

    provider = PostgresReadModelProvider(dsn)
    try:
        with TestClient(create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
            supabase_url="http://kong:8000", supabase_anon_key="anon"), auth_backend=_Auth(),
            read_model_provider=provider)) as client:
            url = "/read-models/analysis/supplier"
            params = {"project_ids": "project-1", "limit": 1}
            assert client.get(url, params=params, headers={"X-CostFlow-Client-Version": "2.2.0"}).status_code == 401
            first = client.get(url, params=params, headers=_headers("user-1"))
            assert first.status_code == 200, first.text
            assert first.json()["payload"] == expected
            assert client.get(url, params=params, headers={**_headers("user-1"), "If-None-Match": first.headers["etag"]}).status_code == 304
            # Read authority is organization-wide for authenticated users; own
            # edit permissions remain enforced by mutation endpoints.
            second = client.get(url, params=params, headers=_headers("user-2"))
            assert second.json()["payload"] == first.json()["payload"]
            bad = client.get("/read-models/analysis/cost_code", params={**params, "cursor": expected["next_cursor"]}, headers=_headers("user-1"))
            assert bad.status_code == 400 and bad.json()["code"] == "invalid_cursor"
    finally:
        provider.close()


@pytest.mark.parametrize("change_kind", ["payment", "preferences"])
def test_publication_serializes_financial_changes_but_not_user_preferences(postgres_dsn, monkeypatch, change_kind):
    _run_async(_concurrent_payment(postgres_dsn, monkeypatch, change_kind))


async def _concurrent_payment(dsn, monkeypatch, change_kind):
    import business_api.project_analysis_outputs as outputs
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, UserContext
    from costflow.services.off_process_cost import payment_id_for

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async def publish():
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                return await outputs.rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    await publish()
    old = await asyncio.to_thread(_read, dsn, view_key="payment")
    old_facts = (await _stored_publication(repository))["facts"]
    written, release = asyncio.Event(), asyncio.Event()
    original = outputs.publish_project_analysis
    async def paused(*args, **kwargs):
        result = await original(*args, **kwargs)
        written.set()
        await asyncio.wait_for(release.wait(), 10)
        return result
    monkeypatch.setattr(outputs, "publish_project_analysis", paused)
    running = asyncio.create_task(publish())
    payment = None
    try:
        await asyncio.wait_for(written.wait(), 10)
        assert await asyncio.to_thread(_read, dsn, view_key="payment") == old
        if change_kind == "payment":
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("select off_process_cost_id from cloud_off_process_cost where id='cost'")
                    parent = str((await cur.fetchone())["off_process_cost_id"])
            key = uuid.uuid4().hex
            body = MutationDryRunRequest(operation="upsert", entity_type="off_process_payment",
                entity_id=payment_id_for(parent, key), base_revision=0, client_mutation_id=key,
                payload={"off_process_cost_id": parent, "amount": "5", "paid_at": "2026-09-01", "idempotency_key": key})
            payment = asyncio.create_task(repository.commit_mutation(body,
                user=UserContext(user_id="alice", role="super_admin"),
                impact=ImpactGraph().resolve("upsert", "off_process_payment"),
                operation_id=key, diagnostics_id="payment-during-publication"))
            await asyncio.sleep(0.05)
            assert not payment.done(), "same-project financial writer must await the publishing scope"
        else:
            body = MutationDryRunRequest(operation="upsert", entity_type="user_column_pref", entity_id="cost_code",
                base_revision=0, client_mutation_id=uuid.uuid4().hex,
                payload={"view_key": "cost_code", "preferences": {"widths": {"flow_no": 222}}})
            result = await repository.commit_mutation(body, user=UserContext(user_id="alice", role="super_admin"),
                impact=ImpactGraph().resolve("upsert", "user_column_pref"), operation_id="preference-during-publication", diagnostics_id="publication-test")
            assert not result.queued_jobs
        release.set()
        await running
    finally:
        release.set()
        if not running.done():
            await running
        monkeypatch.setattr(outputs, "publish_project_analysis", original)
    if change_kind == "payment":
        result = await asyncio.wait_for(payment, 10)
        assert result.queued_jobs
        # The first publication remains a coherent pre-payment generation;
        # the following one incorporates the committed payment exactly once.
        assert (await _stored_publication(repository))["facts"] == old_facts
        with pytest.raises(ReadModelUnavailable, match="awaiting publication"):
            await asyncio.to_thread(_read, dsn, view_key="payment")
        publication = await repository.run_queued_compute_jobs(max_jobs=10)
        assert publication.items and all(item.status == "succeeded" for item in publication.items), publication
    latest = await asyncio.to_thread(_read, dsn, view_key="payment")
    assert sum(row["values"]["payment_amount"] for row in latest["rows"]) == (90 if change_kind == "payment" else 85)
    assert latest["projection_revision"] != old["projection_revision"]
    await repository._pool.close()

@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_candidate_stream_failure_rolls_back_all_heads(postgres_dsn, monkeypatch):
    import business_api.project_analysis_outputs as outputs
    import business_api.project_facts_publication as facts

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','candidate-a','A'),('local','candidate-b','B')")
                await _show_fixture_projects_in_cost_summary(conn)
                async with conn.cursor() as cur:
                    await outputs.rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
            async with repository._pool.connection() as conn:
                before = await (await conn.execute("select project_id,revision,manifest from business_project_analysis_heads order by project_id")).fetchall()
                await conn.execute("update cloud_project_master set project_name='Changed',revision=revision+1 where project_id='project-1'")
            original = facts.prepare_project_candidates
            visited = []
            async def failing(*args, project_id, **kwargs):
                visited.append(project_id)
                if len(visited) == 2:
                    raise RuntimeError('injected candidate failure')
                return await original(*args, project_id=project_id, **kwargs)
            monkeypatch.setattr(facts, 'prepare_project_candidates', failing)
            with pytest.raises(RuntimeError, match='injected candidate failure'):
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        await outputs.rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ['project-1'], "request_scope": {"candidate_change": True, "dependency_global": True}})
            assert len(visited) == 2
            async with repository._pool.connection() as conn:
                after = await (await conn.execute("select project_id,revision,manifest from business_project_analysis_heads order by project_id")).fetchall()
            assert after == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_scoped_deleted_project_retires_current_financial_head_preserves_history(postgres_dsn):
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','retired-peer','Peer')")
                await _show_fixture_projects_in_cost_summary(conn)
                async with conn.cursor() as cur:
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
                before = await (await conn.execute("select project_id,financial_revision from business_project_financial_heads order by project_id")).fetchall()
                history = await (await conn.execute("select count(*) as count from business_project_financial_versions where project_id='retired-peer'")).fetchone()
                await conn.execute("update cloud_project_master set is_deleted=1,revision=revision+1 where project_id='retired-peer'")
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ['retired-peer'], "request_scope": {"candidate_change": True, "dependency_global": True}})
                after = await (await conn.execute("select project_id,financial_revision from business_project_financial_heads order by project_id")).fetchall()
                assert after == [row for row in before if row['project_id'] != 'retired-peer']
                retained = await (await conn.execute("select count(*) as count from business_project_financial_versions where project_id='retired-peer'")).fetchone()
                assert retained == history
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
def test_directory_only_publication_reuses_all_financial_versions(postgres_dsn, monkeypatch):
    import business_api.project_rollup_jobs as rollups
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
                before = await (await conn.execute("select project_id,financial_revision from business_project_financial_heads order by project_id")).fetchall()
                await conn.execute("update cloud_project_master set project_name='Renamed',revision=revision+1 where project_id='project-1'")
            def forbidden(*args, **kwargs):
                raise AssertionError('directory refresh must not recalculate financial amounts')
            monkeypatch.setattr(rollups, 'calculate_p1_project_financial_facts', forbidden)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": [], "request_scope": {
                        "scope_version": 2, "scope_kind": "global", "global_reason": "bootstrap",
                        "write_project_ids": [], "comparison_project_ids": [], "candidate_change": True}})
                    from business_api.dependency_scopes import candidate_directory_hash
                    digest = await candidate_directory_hash(cur)
                    await cur.execute("select count(*) as count from business_project_analysis_heads where manifest->>'candidate_inputs_hash' is distinct from %s", (digest,))
                    assert (await cur.fetchone())['count'] == 0
                after = await (await conn.execute("select project_id,financial_revision from business_project_financial_heads order by project_id")).fetchall()
                assert after == before
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
@pytest.mark.parametrize("reason,candidate_change,source_contract", [
    ("explicit_repair", True, True), ("shared_rule_change", True, False), ("bootstrap", False, False),
])
def test_global_financial_repair_recalculates_changed_amounts_and_new_project(
        postgres_dsn, monkeypatch, reason, candidate_change, source_contract):
    import business_api.project_rollup_jobs as rollups

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    baseline = await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
                before = await (await conn.execute("select values from business_project_financial_current_read "
                    "where project_id='project-1'")).fetchone()
                await conn.execute("update cloud_off_process_cost set amount='61',revision=revision+1 where id='cost'")
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                   "values('local','global-new','New after baseline')")
                await _show_fixture_projects_in_cost_summary(conn)
            calculate, calculations = rollups.calculate_p1_project_financial_facts, []
            def counted(**kwargs):
                calculations.append(1)
                return calculate(**kwargs)
            monkeypatch.setattr(rollups, "calculate_p1_project_financial_facts", counted)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    result = await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": [],
                        "request_scope": {"scope_version": 2, "scope_kind": "global", "global_reason": reason,
                            "write_project_ids": [], "comparison_project_ids": [], "candidate_change": candidate_change,
                            **({"source_contract_rebuild": True} if source_contract else {})}})
                rows = await (await conn.execute("select project_id,values,output_revision "
                    "from business_project_financial_current_read order by project_id")).fetchall()
                snapshots = await (await conn.execute("select project_id,payload_gzip,content_hash "
                    "from business_project_runtime_snapshots where revision=%s", (result.output_revision,))).fetchall()
            assert result.output_revision > baseline.output_revision
            assert calculations, "a financial global request must not take directory-only copy-forward"
            values = {row["project_id"]: row["values"] for row in rows}
            assert set(values) == {"project-1", "global-new"}
            assert values["project-1"]["summary_incurred_cost"] == before["values"]["summary_incurred_cost"] + 11
            assert all(row["output_revision"] == result.output_revision for row in rows)
            assert {row["project_id"] for row in snapshots} == set(values)
            from costflow.services.project_fact_views import _financial_facts_by_code
            from costflow.services.project_facts import (
                CANONICAL_FINANCIAL_SCHEMA,
                SCHEMA_VERSION,
                decode_project_facts,
            )
            for row in snapshots:
                packet, scope, _ = decode_project_facts(gzip.decompress(row["payload_gzip"]), expected_hash=row["content_hash"],
                    expected_org_id="local", expected_project_id=row["project_id"])
                project_id = row["project_id"]
                expected_values = values[project_id]
                financial_rows = packet["scope"]["project_financial_rows"]
                assert len(financial_rows) == 1 and financial_rows[0]["project_id"] == project_id
                assert financial_rows[0]["output_revision"] == result.output_revision
                if packet["schema_version"] == CANONICAL_FINANCIAL_SCHEMA:
                    assert financial_rows[0]["values"] == expected_values
                else:
                    # v2 carries cost-code financials in scope.facts, not a
                    # duplicate financial_by_cost_code inside summary values.
                    assert packet["schema_version"] == SCHEMA_VERSION
                    assert financial_rows[0]["values"] == {
                        key: value for key, value in expected_values.items() if key != "financial_by_cost_code"}
                expected_facts = _financial_facts_by_code(
                    [{"project_id": project_id, "values": expected_values, "output_revision": result.output_revision}],
                    project_ids=(project_id,), entries=scope["entries"], expected_revision=result.output_revision,
                    presented_codes=tuple(sorted({str(flow.get("scope_cost_code") or "").strip() for flow in scope["flows"]})))
                assert scope["facts"] == expected_facts
                if project_id == "global-new":
                    assert expected_values["financial_by_cost_code"] == [] and scope["flows"] == []
                    assert set(scope["facts"]) == set(scope["entries"])
                    assert all(fact[field] == 0 for fact in scope["facts"].values()
                        for field in ("budget_amount", "incurred_amount", "paid_amount", "contract_amount", "dynamic_amount", "row_count"))
        finally:
            await repository._pool.close()
    _run_async(scenario())
