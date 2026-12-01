"""Financial seals and one requested fact packet through real worker transactions."""

import asyncio
import uuid

import pytest
from psycopg import Connection
from psycopg.rows import dict_row

from business_api.deferred_project_publication import (
    DEFERRED_PUBLICATION_MODE,
    MATERIALIZE_PROJECT_FACTS_JOB,
    queue_project_facts,
    read_project_input_status,
    target_for_status,
)
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_master_edit_history_postgres import _commit
from tests.test_project_analysis_outputs_postgres import (
    _seed,
    _show_fixture_projects_in_cost_summary,
)
from tests.test_projection_project_concurrency_postgres import _queue_job

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


def _status(dsn, project="project-1"):
    with Connection.connect(dsn, row_factory=dict_row) as conn:
        conn.execute("set transaction isolation level repeatable read read only")
        return read_project_input_status(lambda sql, args: conn.execute(sql, args).fetchall(),
                                         org_id="local", project_id=project)


def _admit(dsn, project="project-1"):
    with Connection.connect(dsn, row_factory=dict_row) as conn:
        return queue_project_facts(conn, org_id="local", project_id=project)


def _read_clients(dsn, *, expected_cost=120, expected_leaves=4):
    from costflow.services.project_fact_views import build_project_view_native
    from costflow.services.project_facts import project_facts_content_hash

    clients = []
    for _ in range(2):
        provider = PostgresReadModelProvider(dsn)
        try:
            facts, digest, revision, _generated = provider.project_runtime_snapshot(
                project_id="project-1", view_key="project_facts", metadata_only=False)
            assert project_facts_content_hash(facts) == digest
            views = {view: build_project_view_native(facts, view, expected_hash=digest,
                expected_org_id="local", expected_project_id="project-1")
                for view in ("cost_code", "fee_category", "supplier", "payment", "cost_summary_detail")}
            assert views["cost_summary_detail"]["rows"][0]["values"]["csd_cost"] == expected_cost
            assert len(facts["leaves"]) == expected_leaves
            clients.append((facts, digest, revision, views))
        finally:
            provider.close()
    assert clients[0] == clients[1]
    return clients[0]


async def _rows(repository, sql, params=()):
    async with repository._pool.connection() as conn:
        return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]


def test_contract_display_context_ignores_other_project_allocations(postgres_dsn):
    from business_api.analysis_projections import read_cost_scope_contract_rows
    from business_api.project_analysis_outputs import _build_with_transaction_reader
    from costflow.services.project_facts import project_contract_context_ref

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name,contract_amount) "
                                   "values('context-contract','local','project-1','Shared contract',100)")
                await conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,scope_cost_code,split_amount) "
                                   "values('context-a','local','context-contract','project-1','01-01-0010',60),"
                                   "('context-b','local','context-contract','context-peer','01-01-0010',40)")

            async def read():
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        return await _build_with_transaction_reader(cur, lambda fetchall: read_cost_scope_contract_rows(
                            fetchall, org_id="local", project_ids=("project-1",)))

            before = await read()
            assert len(before) == 1 and before[0]["line_id"] == "context-a"
            assert before[0]["split_amount"] == 60
            reference = project_contract_context_ref(before, project_id="project-1")
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_contract_ledger_lines set split_amount=35,revision=revision+1 where id='context-b'")
            assert project_contract_context_ref(await read(), project_id="project-1") == reference
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_contract_ledger set vendor_name='Updated supplier',revision=revision+1 where id='context-contract'")
            after = await read()
            assert after[0]["split_amount"] == 60
            assert project_contract_context_ref(after, project_id="project-1") != reference
        finally:
            await repository._pool.close()

    _run_async(scenario())


async def _initial_financial(repository, *, seed_extension=None):
    await _seed(repository, seed_profile=False)
    async with repository._pool.connection() as conn:
        await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                           "values('local','deferred-peer','Independent project')")
        await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                           "values('local','project-1','yes'),('local','deferred-peer','yes') "
                           "on conflict(org_id,project_id) do nothing")
        if seed_extension is not None:
            await seed_extension(conn)
        await _queue_job(conn, uuid.uuid4().hex, [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
    run = await repository.run_queued_compute_jobs(max_jobs=1)
    assert len(run.items) == 1 and run.items[0].status == "succeeded", run.model_dump()
    assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
    assert await _rows(repository, "select project_id from business_project_runtime_snapshots") == []


def test_cost_summary_request_reuses_only_the_same_verified_snapshot(postgres_dsn, monkeypatch):
    from business_api import deferred_project_publication as publication
    from business_api.read_models import ReadModelPending, ReadModelUnavailable

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    verified = []
    read_statuses = publication.read_project_input_statuses

    def counted(*args, **kwargs):
        verified.append(tuple(kwargs["project_ids"]))
        return read_statuses(*args, **kwargs)

    monkeypatch.setattr(publication, "read_project_input_statuses", counted)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        provider = PostgresReadModelProvider(postgres_dsn)

        async def read(project):
            return await asyncio.to_thread(provider.require_runtime_project_inputs,
                {"scope_key": "__org__", "project_ids": (project,), "view_key": "cost_summary"})

        try:
            await _initial_financial(repository)
            with publication.financial_generation_read_scope(enabled=True):
                # Different pooled reads may legitimately see different MVCC
                # snapshots when a background transaction advances the cluster.
                # Import one actual snapshot to exercise cross-connection reuse.
                from psycopg import sql

                async with repository._pool.connection() as exporter:
                    await exporter.execute("set transaction isolation level repeatable read read only")
                    exported = await (await exporter.execute("select pg_export_snapshot() as token")).fetchone()
                    statement = sql.SQL("set transaction snapshot {}").format(sql.Literal(exported["token"]))
                    read_consistently = provider._read_consistently

                    def in_snapshot(callback):
                        def imported():
                            provider._read_context.connection.execute(statement)
                            return callback()
                        return read_consistently(imported)

                    with monkeypatch.context() as scope:
                        scope.setattr(provider, "_read_consistently", in_snapshot)
                        first = await read("project-1")
                        before = len(verified)
                        assert await read("project-1") == first and len(verified) == before
                        with publication.financial_generation_read_scope(enabled=True):
                            assert await read("project-1") == first and len(verified) == before + 1
                assert (await read("deferred-peer"))[0][0] == "deferred-peer"
                assert await read("project-1") == first
                async with repository._pool.connection() as conn:
                    await _queue_job(conn, "leased-peer", ["deferred-peer"], status="leased")
                # Lease status can change with the clock even with an identical
                # MVCC snapshot. Keep every full guard active until it is terminal.
                before = len(verified)
                assert await read("project-1") == await read("project-1") == first
                assert len(verified) == before + 2
                with pytest.raises(ReadModelPending):
                    await read("deferred-peer")
                async with repository._pool.connection() as conn:
                    await conn.execute("update business_compute_jobs set status='succeeded' where job_id='leased-peer'")
                assert await read("project-1") == first
                async with repository._pool.connection() as conn:
                    await conn.execute("insert into business_dependency_revisions(org_id,scope_key,revision) "
                        "values('local','project:project-1',1) on conflict(org_id,scope_key) do update "
                        "set revision=business_dependency_revisions.revision+1")
                with pytest.raises(ReadModelUnavailable, match="complete successful publication"):
                    await read("project-1")
        finally:
            provider.close()
            await repository._pool.close()

    _run_async(scenario())


def test_generation_guard_omits_financial_bodies_without_changing_states(postgres_dsn, monkeypatch, record_property):
    import json

    from business_api.deferred_project_publication import read_project_input_statuses
    from business_api.project_analysis_outputs import _build_with_transaction_reader

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    async def compare(expected):
                        def read(fetch):
                            args = dict(org_id="local", project_ids=("project-1",))
                            full = read_project_input_statuses(fetch, **args)
                            compact = read_project_input_statuses(fetch, **args, include_financial_values=False)
                            return full, compact
                        full, compact = await _build_with_transaction_reader(cur, read)
                        assert full["project-1"]["state"] == expected
                        values = full["project-1"]["financial_values"]
                        assert "financial_by_cost_code" in values
                        assert compact == {"project-1": {**full["project-1"], "financial_values": {
                            "financial_output_revision": values["financial_output_revision"]}}}
                        return len(json.dumps(full)), len(json.dumps(compact))

                    full_bytes, compact_bytes = await compare("ready")
                    record_property("full_status_json_bytes", full_bytes)
                    record_property("generation_status_json_bytes", compact_bytes)
                    assert compact_bytes < full_bytes
                    for state, expected in (("queued", "pending"), ("dead", "failed")):
                        await cur.execute("savepoint status_case")
                        await _queue_job(conn, "guard-status-case", ["project-1"], status=state)
                        await compare(expected)
                        await cur.execute("rollback to savepoint status_case")
                    await cur.execute("insert into business_dependency_revisions(org_id,scope_key,revision) "
                        "values('local','project:project-1',1) on conflict(org_id,scope_key) "
                        "do update set revision=business_dependency_revisions.revision+1")
                    await compare("unsealed")
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("include_values", [False, True])
def test_generation_status_limits_history_before_financial_expansion(
    postgres_dsn, monkeypatch, record_property, legacy, include_values,
):
    from business_api.deferred_project_publication import read_project_input_statuses
    from business_api.project_analysis_outputs import _build_with_transaction_reader

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into business_project_rollup_outputs(output_revision,job_id,job_type,"
                    "project_ids,row_count,content_hash,content_hash_schema,storage_schema) select n,'history-'||n,"
                    "job_type,project_ids,row_count,content_hash,content_hash_schema,storage_schema "
                    "from business_project_rollup_outputs cross join generate_series(2,24) n where output_revision=1")
                await conn.execute("insert into business_project_financial_publications(org_id,output_revision,project_id,"
                    "financial_revision,input_hash,presentation_hash) select org_id,n,project_id,financial_revision,input_hash,"
                    "presentation_hash from business_project_financial_publications cross join generate_series(2,24) n "
                    "where output_revision=1")
                if legacy:
                    await conn.execute("insert into business_project_rollup_snapshot_rows(output_revision,org_id,project_id,"
                        "values,input_proof,input_hash) select output_revision,org_id,project_id,values,input_proof,input_hash "
                        "from business_project_financial_snapshot_read where output_revision=24")
                    await conn.execute("update business_project_rollup_outputs set storage_schema='legacy' where output_revision=24")
                reference = await (await conn.execute("select values,input_proof,input_hash from business_project_financial_snapshot_read "
                    "where output_revision=24 and project_id='project-1'")).fetchone()
                plans = []
                async with conn.cursor() as cur:
                    def read(fetch):
                        def measured(sql, args):
                            if "pending_jobs as materialized" in sql:
                                plans.append(fetch("explain (analyze,buffers,format json) " + sql, args)[0]["QUERY PLAN"][0]["Plan"])
                            return fetch(sql, args)
                        return read_project_input_statuses(measured, org_id="local", project_ids=("project-1",),
                            include_financial_values=include_values)
                    state = (await _build_with_transaction_reader(cur, read))["project-1"]
                assert state["state"] == "ready" and state["financial_revision"] == 24
                assert state["input_hash"] == reference["input_hash"] and state["input_proof"] == reference["input_proof"]
                assert state["financial_values"] == (reference["values"] if include_values else {
                    "financial_output_revision": reference["values"]["financial_output_revision"]})

                def nodes(node):
                    yield node
                    for child in node.get("Plans", []):
                        yield from nodes(child)
                snapshot = next(node for node in nodes(plans[0]) if node.get("Subplan Name") == "CTE snapshots")
                expanded = [node["Actual Rows"] * node["Actual Loops"] for node in nodes(snapshot)
                            if node["Node Type"] == "Append"]
                record_property("snapshot_append_rows", expanded)
                assert expanded and max(expanded) <= 1, "history and unselected projects must not expand financial bodies"
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_scoped_financial_summary_reads_only_selected_head(postgres_dsn, monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                   "values ('local','hidden','Hidden without financial publication')")
            with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
                conn.execute("set transaction isolation level repeatable read read only")
                batches = []
                def reader(sql, params):
                    rows = conn.execute(sql, params).fetchall()
                    batches.append(rows)
                    return rows
                provider = PostgresReadModelProvider(postgres_dsn, org_id="local", query_runner=reader)
                full = provider.financial_summary(project_ids=(), scope_key="__org__")
                assert full["project_count"] == 2
                legacy_values = conn.execute("select project_id,values - 'financial_by_cost_code' as values "
                    "from business_project_financial_snapshot_read where org_id='local' and output_revision="
                    "(select max(output_revision) from business_project_rollup_outputs) order by project_id").fetchall()
                assert [{"project_id": row["project_id"], "values": row["values"]}
                        for row in batches[0]] == legacy_values
                batches.clear()
                scoped = provider.financial_summary(project_ids=("project-1",), scope_key="project-1")
                assert len(batches) == 1 and len(batches[0]) == 1
                assert batches[0][0]["project_id"] == "project-1"
                assert scoped["project_count"] == 1
                assert scoped["metrics"]["incurred_cost"] == full["metrics"]["incurred_cost"] == 120
                assert scoped["project_revisions"] == {"project-1": full["project_revisions"]["project-1"]}
                from business_api.read_models import ReadModelUnavailable
                with pytest.raises(ReadModelUnavailable, match="financial calculation is disabled"):
                    provider.financial_summary(project_ids=("hidden",), scope_key="hidden")
                mixed = provider.financial_summary(project_ids=("hidden", "project-1"), scope_key="__org__")
                assert mixed["metrics"] == scoped["metrics"]
                assert mixed["project_count"] == 1
                with pytest.raises(ReadModelUnavailable, match="incomplete for requested projects"):
                    provider.financial_summary(project_ids=("missing",), scope_key="missing")
        finally:
            await repository._pool.close()
    _run_async(scenario())


def test_repeated_notes_reopen_without_financial_versions_then_amount_edit(postgres_dsn, monkeypatch):
    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                        before=FinancialLeafBaseline({}, 0))
                    await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
            _admit(postgres_dsn)
            assert (await repository.run_queued_compute_jobs(max_jobs=1)).completed == 1
            _, previous_digest, initial_revision, _ = _read_clients(postgres_dsn)
            financial_sql = "select project_id,financial_revision,xmin::text as physical from business_project_financial_heads order by project_id"
            financial_before = await _rows(repository, financial_sql)
            packet_sql = ("select revision,content_hash,payload_gzip from business_project_runtime_snapshots "
                          "where project_id='project-1' order by revision,content_hash")
            def complete_flow_image():
                from business_api.contract_candidates import contract_candidate_catalog
                from business_api.runtime_snapshots import normalize_runtime_snapshot

                provider = PostgresReadModelProvider(postgres_dsn)
                try:
                    native = provider.read_complete_flow_projection_at_event(project_ids=("project-1",), event_sequence=0)
                    catalog = contract_candidate_catalog(provider.contract_ledger(project_ids=("project-1",)))
                    rows = normalize_runtime_snapshot("flow", native, candidate_sources={"contract_ledger": catalog})["rows"]
                    return next(row for row in rows if row["row_key"] == "published-1-0")
                finally:
                    provider.close()

            revision = 1
            targets = set()
            for field, value, cost in (("remark", "First note", 120), ("remark", "Second note", 120),
                                       ("split_amount", "35.75", 130.75)):
                packets_before = await _rows(repository, packet_sql)
                body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="published-1-0",
                    client_mutation_id=uuid.uuid4().hex, expected_revision=revision,
                    payload={"project_id": "project-1", "field_key": field, "new_value": value})
                kwargs = {"user": UserContext(user_id="test", role="super_admin"),
                          "impact": ImpactGraph().resolve("update", "split_row"),
                          "operation_id": uuid.uuid4().hex, "diagnostics_id": "display-generation"}
                before_flow = await asyncio.to_thread(complete_flow_image)
                result = await repository.commit_mutation(body, **kwargs)
                after_flow = await asyncio.to_thread(complete_flow_image)
                from business_api.change_events import PostgresChangeEventStore
                from costflow.services.scalar_edit_delta import value_hash, verified_scalar_delta

                item = result.authoritative["committed_delta"]["projects"]["project-1"]
                change = item["flow_leaf_change"]
                assert change["base_row_hash"] == value_hash(before_flow)
                assert change["upsert"] == after_flow
                assert change["target_row_hash"] == value_hash(after_flow)
                verified_scalar_delta(result.authoritative, result.content_hash, client_mutation_id=body.client_mutation_id)
                from copy import deepcopy

                stale = deepcopy(result.authoritative)
                stale_change = stale["committed_delta"]["projects"]["project-1"]["flow_leaf_change"]
                stale_change["upsert"]["row_revision"] -= 1
                stale_change["target_row_hash"] = value_hash(stale_change["upsert"])
                with pytest.raises(ValueError, match="FLOW image content"):
                    verified_scalar_delta(stale, value_hash(stale))
                events = PostgresChangeEventStore(postgres_dsn, connection_pool=repository._pool)
                page = await events.list_events(scope_key="project-1")
                event = next(event for event in page.items if event.audit_id == result.audit_id)
                verified_scalar_delta(event.authoritative, event.content_hash, client_mutation_id=body.client_mutation_id)
                assert event.authoritative["committed_delta"]["projects"]["project-1"]["flow_leaf_change"] == change
                repeated = await repository.commit_mutation(body, **kwargs)
                assert repeated.authoritative == result.authoritative
                revision += 1
                state = _status(postgres_dsn)
                target = target_for_status(org_id="local", project_id="project-1", status=state)
                assert target not in targets
                targets.add(target)
                assert _admit(postgres_dsn) == "pending"
                run = await repository.run_queued_compute_jobs(max_jobs=1)
                assert run.completed == 1 and run.failed == 0, run.model_dump()
                facts, digest, packet_revision, _ = _read_clients(postgres_dsn, expected_cost=cost)
                assert _admit(postgres_dsn) == "ready"
                assert digest != previous_digest
                leaf = next(row for row in facts["leaves"] if row["row_id"] == body.entity_id)
                assert leaf["remark"] == (value if field == "remark" else "Second note")
                packets = await _rows(repository, packet_sql)
                assert len(packets) == 2
                retained = next(row for row in packets_before if row["content_hash"] == previous_digest)
                assert retained in packets  # Existing canonical bytes are never overwritten.
                if field == "remark":
                    assert packet_revision == initial_revision
                    assert await _rows(repository, financial_sql) == financial_before
                else:
                    assert [row for row in await _rows(repository, financial_sql) if row["project_id"] != "project-1"] == [
                        row for row in financial_before if row["project_id"] != "project-1"]
                previous_digest = digest
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("ack_before_metadata", [False, True])
def test_scalar_candidate_chain_keeps_transfer_anchor_without_reopening(postgres_dsn, monkeypatch, tmp_path, ack_before_metadata):
    from dataclasses import replace

    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest
    from costflow.services.flow_row_store import freeze_flow_value
    from costflow.services.project_bucket_hash import project_bucket_index
    from costflow.services.project_fact_store import ProjectFactStore
    from costflow.services.scalar_edit_delta import (
        ScalarDeltaBaseMismatch,
        apply_financial_values,
        apply_scalar_project_leaves,
        assemble_scalar_project_candidate,
        attach_scalar_flow_identity,
        attach_scalar_presentation,
        attach_scalar_project_authority,
        attach_scalar_supplier_masters,
        retain_financial_values,
        verify_scalar_candidate_content,
    )

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        local_cache = None
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                        before=FinancialLeafBaseline({}, 0))
                    await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
            _admit(postgres_dsn)
            assert (await repository.run_queued_compute_jobs(max_jobs=1)).completed == 1
            facts, _, _, _ = _read_clients(postgres_dsn)
            current = original = ProjectFactStore(facts)
            import json
            import sqlite3
            import zlib

            from costflow.services.project_block_cache import initialize, read, read_nodes, write
            from tests.test_cloud_runtime import _Protector

            local_cache = sqlite3.connect(tmp_path / "project-blocks.sqlite")
            initialize(local_cache)
            protector, encoded_buckets = _Protector(), []
            from costflow.services.cloud_runtime import (
                CloudScope,
                SnapshotEnvelope,
                SnapshotManifest,
                SnapshotVerificationError,
                VerifiedSnapshotStore,
                canonical_snapshot_content_hash,
            )

            active_cache = VerifiedSnapshotStore(tmp_path / "active-project.sqlite", protector=_Protector())
            active_envelope = active_cache.activate(SnapshotEnvelope(
                SnapshotManifest(CloudScope("reader", "local", "project-1", "project_facts"),
                    revision=original["revision"], content_hash=canonical_snapshot_content_hash(original),
                    event_sequence=0, state="ready"), original))
            def encode(value):
                if "bucket_id" in value:
                    encoded_buckets.append(value["bucket_id"])
                return protector.protect(zlib.compress(json.dumps(value, ensure_ascii=False).encode()))
            def persisted_blocks():
                return local_cache.execute("select bucket_id,payload from verified_project_blocks order by bucket_id").fetchall()
            with local_cache:
                local_cache.execute("BEGIN IMMEDIATE")
                cache_head = write(local_cache, "reader:local:project-1", original, encode)
            assert len(encoded_buckets) == 256
            packet_sql = "select content_hash,payload_gzip from business_project_runtime_snapshots where project_id='project-1'"
            original_packets = await _rows(repository, packet_sql)
            from costflow.services.cloud_runtime import (
                HttpCloudRuntime,
                HttpxCloudRuntimeAdapter,
                MutationCommand,
            )
            from tests.test_project_facts_runtime import _FactsAdapter

            ack_adapter = _FactsAdapter(facts)
            ack_adapter.user_id = "reader"
            ack_runtime = HttpCloudRuntime(ack_adapter,
                cache=VerifiedSnapshotStore(tmp_path / "ack-project.sqlite", protector=_Protector()),
                authorized_project_ids=("project-1",))
            peer_adapter = _FactsAdapter(facts)
            peer_adapter.user_id = "reader"
            peer_runtime = HttpCloudRuntime(peer_adapter,
                cache=VerifiedSnapshotStore(tmp_path / "peer-project.sqlite", protector=_Protector()),
                authorized_project_ids=("project-1",))
            edits = [("published-1-0", "remark", "First note"),
                     ("published-1-0", "split_amount", "35.75"),
                     ("published-1-0", "remark", "Second note"),
                     ("published-2-0", "include_in_dynamic", "no"),
                     ("published-2-0", "include_in_dynamic", "yes"),
                     ("published-2-0", "recognized_vendor_name", "Recipient A"),
                     ("published-2-0", "recognized_vendor_name", "Recipient B")]
            leaf_revisions = {}
            for sequence, (row_id, field, value) in enumerate(edits, 1):
                leaf_revision = leaf_revisions.get(row_id, 1)
                body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=row_id,
                    client_mutation_id=uuid.uuid4().hex, expected_revision=leaf_revision,
                    payload={"project_id": "project-1", "field_key": field, "new_value": value})
                result = await repository.commit_mutation(body, user=UserContext(user_id="test", role="super_admin"),
                    impact=ImpactGraph().resolve("update", "split_row"), operation_id=uuid.uuid4().hex,
                    diagnostics_id="continuous-content")
                leaf_revisions[row_id] = int(result.revision)
                parsed_ack = HttpxCloudRuntimeAdapter._mutation_result(result.model_dump(mode="json"))
                if sequence == 1:
                    ack_adapter.sequence = next(event.previous_scope_sequence for event in parsed_ack.scope_events
                                                if event.scope_key == "project-1")
                    ack_runtime.load_authoritative_snapshot(active_envelope.manifest.scope)
                    peer_adapter.sequence = ack_adapter.sequence
                    peer_runtime.load_authoritative_snapshot(active_envelope.manifest.scope)
                def delivered_ack(command, *, expected_user_id, response=parsed_ack):
                    assert expected_user_id == "reader"
                    return response
                monkeypatch.setattr(ack_adapter, "submit_mutation", delivered_ack, raising=False)
                command = MutationCommand("update", "split_row", row_id,
                    field_key=field, expected_revision=str(leaf_revision), idempotency_key=body.client_mutation_id,
                    client_mutation_id=body.client_mutation_id)
                def accept_ack(command=command):
                    return ack_runtime.submit_mutation(command, expected_user_id="reader")
                ack_cached = ack_runtime._cache.load_current(active_envelope.manifest.scope)
                if ack_before_metadata and sequence == 2:
                    import copy

                    from costflow.services.scalar_edit_delta import value_hash

                    for fault in ("base_root", "base_publication_revision", "base_delta_sequence"):
                        bad_payload = copy.deepcopy(parsed_ack.payload)
                        receipt = bad_payload["committed_delta"]["projects"]["project-1"]["content_delta"]
                        if fault == "base_root":
                            receipt[fault] = "0" * 64
                        else:
                            receipt[fault] += 1
                            if fault == "base_delta_sequence":
                                receipt["target_delta_sequence"] += 1
                        bad_ack = replace(parsed_ack, payload=bad_payload, content_hash=value_hash(bad_payload))
                        with monkeypatch.context() as guard:
                            guard.setattr(ack_adapter, "submit_mutation",
                                lambda command, *, expected_user_id, response=bad_ack: response)
                            assert accept_ack().financial_candidates == ()
                        retained = ack_runtime._cache.load_current(active_envelope.manifest.scope)
                        assert retained.manifest == ack_cached.manifest
                        assert retained.payload.bucket_index.root == ack_cached.payload.bucket_index.root
                delivered = accept_ack() if ack_before_metadata else None
                if sequence > 1:
                    from costflow.services.cloud_runtime import ChangeEvent

                    history_event = (await _rows(repository,
                        "select delivery_sequence,previous_scope_sequence,revision,content_hash,authoritative_result "
                        "from business_change_events where entity_type='edit_history' and delivery_sequence>%s "
                        "order by delivery_sequence limit 1", (ack_cached.manifest.event_sequence,)))[0]
                    notice = ChangeEvent(sequence=history_event["delivery_sequence"], scope=ack_cached.manifest.scope,
                        revision=str(history_event["revision"]), content_hash=history_event["content_hash"],
                        entity_type="edit_history", event_type="mutation", payload=history_event["authoritative_result"],
                        previous_visible_sequence=history_event["previous_scope_sequence"])
                    def history_stream(scope, *, last_event_id, stop_event=None, event=notice):
                        yield event
                    monkeypatch.setattr(ack_adapter, "stream_scope_changes", history_stream, raising=False)
                    events = ack_runtime.subscribe_scope_changes(ack_cached.manifest.scope,
                                                                 last_event_id=ack_cached.manifest.event_sequence)
                    assert next(events) == notice
                    events.close()
                    after_metadata = ack_runtime._cache.load_current(ack_cached.manifest.scope)
                    if ack_before_metadata:
                        assert len(delivered.financial_candidates) == 1
                        assert after_metadata.manifest.event_sequence == parsed_ack.event_sequence
                        assert after_metadata.payload.delta_sequence == sequence
                    else:
                        assert after_metadata.manifest.event_sequence == notice.sequence
                        assert after_metadata.payload == ack_cached.payload
                        assert after_metadata.payload.delta_sequence == sequence - 1
                    assert ack_adapter.snapshot_calls == 1
                    monkeypatch.setattr(peer_adapter, "stream_scope_changes", history_stream, raising=False)
                    peer_events = peer_runtime.subscribe_scope_changes(ack_cached.manifest.scope,
                                                                       last_event_id=ack_cached.manifest.event_sequence)
                    assert next(peer_events) == notice
                    peer_events.close()
                if not ack_before_metadata:
                    delivered = accept_ack()
                assert len(delivered.financial_candidates) == 1
                assert ack_adapter.snapshot_calls == 1
                delta = result.authoritative["committed_delta"]
                item = delta["projects"]["project-1"]
                values = current["scope"]["project_financial_rows"][0]["values"]
                candidate = (apply_financial_values(values, item["financial"], org_id="local", project_id="project-1")
                    if "financial" in item else retain_financial_values(values, item["unchanged_financial_ref"],
                        org_id="local", project_id="project-1"))
                candidate = attach_scalar_presentation(candidate, item, current["scope"])
                candidate = apply_scalar_project_leaves(candidate, item, current)
                candidate = attach_scalar_flow_identity(candidate, item, current)
                candidate = attach_scalar_supplier_masters(candidate, item, current)
                candidate = attach_scalar_project_authority(candidate, item, current)
                candidate = assemble_scalar_project_candidate(candidate, item, current)
                def no_full_scan(*args, **kwargs):
                    raise AssertionError("continuous scalar candidates must not hash full content")
                with monkeypatch.context() as guard:
                    guard.setattr("costflow.services.project_bucket_hash.project_content_nodes", no_full_scan)
                    verified = verify_scalar_candidate_content(candidate, item, current, operation_id=delta["operation_id"])
                    peer_position = next(number for number, leaf in enumerate(candidate.project_facts["leaves"])
                                         if leaf["row_id"] != body.entity_id)
                    bad_leaves = list(candidate.project_facts["leaves"])
                    bad_leaves[peer_position] = {**bad_leaves[peer_position], "remark": "Unrelated alteration"}
                    bad = replace(candidate, project_facts=freeze_flow_value({**candidate.project_facts, "leaves": bad_leaves}))
                    with pytest.raises(ValueError, match="unrelated rows"):
                        verify_scalar_candidate_content(bad, item, current, operation_id=delta["operation_id"])
                successor = verified.project_store
                assert isinstance(successor, ProjectFactStore)
                assert successor.publication_revision == original.publication_revision
                assert successor.delta_sequence == sequence
                expected_suppliers = {"A"} if sequence in {4, 6} else {"A", "B"}
                assert {master["vendor_id"] for master in successor["supplier_masters"]} == expected_suppliers
                assert set(successor["authority"]["supplier"]) == {
                    key for identity in expected_suppliers for key in (identity, f"supplier:master:{identity}")}
                assert successor.leaf_positions is current.leaf_positions
                assert successor.source_positions is current.source_positions
                assert successor.bucket_index.manifest() == project_bucket_index(successor).manifest()
                server = (await _rows(repository, "select manifest,delta_sequence from business_project_content_heads where project_id='project-1'"))[0]
                assert server["manifest"] == successor.bucket_index.manifest()
                assert server["delta_sequence"] == sequence
                ack_cached = ack_runtime._cache.load_current(active_envelope.manifest.scope)
                assert ack_cached.payload.bucket_index.root == successor.bucket_index.root
                assert ack_cached.payload.delta_sequence == sequence
                assert ack_cached.manifest.content_hash_schema == "project_bucket_root.v2"
                from costflow.services.cloud_runtime import ChangeEvent

                event_row = (await _rows(repository,
                    "select delivery_sequence,previous_scope_sequence,operation_id,revision,content_hash,authoritative_result,"
                    "operation,entity_type,entity_id,field_key from business_change_events "
                    "where audit_id=%s and scope_key='project-1'", (result.audit_id,)))[0]
                business_event = ChangeEvent(sequence=event_row["delivery_sequence"], scope=ack_cached.manifest.scope,
                    revision=str(event_row["revision"]), content_hash=event_row["content_hash"],
                    payload=event_row["authoritative_result"], event_type="mutation", client_mutation_id=body.client_mutation_id,
                    previous_scope_sequence=event_row["previous_scope_sequence"],
                    **{key: event_row[key] for key in ("operation_id", "operation", "entity_type", "entity_id", "field_key")})
                def business_stream(scope, *, last_event_id, stop_event=None, event=business_event):
                    yield event
                for client, adapter in ((peer_runtime, peer_adapter), (ack_runtime, ack_adapter)):
                    monkeypatch.setattr(adapter, "stream_scope_changes", business_stream, raising=False)
                    stream = client.subscribe_scope_changes(ack_cached.manifest.scope,
                                                             last_event_id=business_event.previous_scope_sequence)
                    applied = next(stream)
                    stream.close()
                    assert applied.project_delta_applied
                    assert len(applied.financial_candidates) == (1 if client is peer_runtime else 0)
                    cached_peer = client._cache.load_current(ack_cached.manifest.scope)
                    assert cached_peer.payload.bucket_index.root == successor.bucket_index.root
                    assert cached_peer.payload.delta_sequence == sequence
                    assert adapter.snapshot_calls == 1
                target_envelope = SnapshotEnvelope(SnapshotManifest(active_envelope.manifest.scope,
                    revision=successor["revision"], content_hash=successor.bucket_index.root,
                    content_hash_schema="project_bucket_root.v2", event_sequence=sequence, state="ready"), successor)
                previous_envelope = active_envelope
                protect_calls = 0
                original_protect = active_cache._protector.protect
                def fail_cache_protection(body, protect=original_protect):
                    nonlocal protect_calls
                    protect_calls += 1
                    if protect_calls == 2:
                        raise RuntimeError("interrupted incremental cache transaction")
                    return protect(body)
                with monkeypatch.context() as guard:
                    guard.setattr(active_cache._protector, "protect", fail_cache_protection)
                    with pytest.raises(RuntimeError, match="incremental cache transaction"):
                        active_cache.commit_project_candidate(target_envelope, base=previous_envelope)
                assert active_cache.load_current(previous_envelope.manifest.scope) == previous_envelope
                active_envelope = active_cache.commit_project_candidate(target_envelope, base=previous_envelope)
                reopened_cache = VerifiedSnapshotStore(tmp_path / "active-project.sqlite", protector=_Protector())
                reloaded = reopened_cache.load_current(active_envelope.manifest.scope)
                assert reloaded is not None and reloaded.manifest == active_envelope.manifest
                assert reloaded.payload == successor
                assert reloaded.payload.publication_revision == original.publication_revision
                assert reloaded.payload.delta_sequence == sequence
                assert reopened_cache.load(active_envelope.manifest).payload == successor
                from costflow.services.project_fact_snapshot import materialize_project_view

                subject = materialize_project_view(reloaded.payload, "cost_code",
                    expected_hash=reloaded.manifest.content_hash, content_hash_schema=reloaded.manifest.content_hash_schema,
                    expected_org_id="local", expected_project_id="project-1")
                assert subject["source_authority"]["content_hash"] == successor.bucket_index.root
                assert subject["source_authority"]["content_hash_schema"] == "project_bucket_root.v2"
                assert subject["state"] in {"ready", "verified_empty"}
                with pytest.raises(SnapshotVerificationError, match="base changed"):
                    reopened_cache.commit_project_candidate(target_envelope, base=previous_envelope)
                assert reopened_cache.load_current(active_envelope.manifest.scope).payload == successor
                active_cache, active_envelope = reopened_cache, reloaded
                blocks_before = persisted_blocks()
                encoded_buckets.clear()
                def failing_encode(value):
                    protected = encode(value)
                    if len(encoded_buckets) == 2:
                        raise RuntimeError("injected bucket protection failure")
                    return protected
                with pytest.raises(RuntimeError, match="bucket protection failure"), local_cache:
                    local_cache.execute("BEGIN IMMEDIATE")
                    write(local_cache, "reader:local:project-1", successor, failing_encode, previous=cache_head)
                assert persisted_blocks() == blocks_before
                encoded_buckets.clear()
                layout_before = local_cache.execute("SELECT payload FROM verified_project_layout").fetchone()[0]
                writes_before = local_cache.total_changes
                with local_cache:
                    local_cache.execute("BEGIN IMMEDIATE")
                    cache_head = write(local_cache, "reader:local:project-1", successor, encode, previous=cache_head)
                expected_buckets = {int(number) for number in item["content_delta"]["changed_bucket_hashes"]}
                assert set(encoded_buckets) == expected_buckets
                layout_after = local_cache.execute("SELECT payload FROM verified_project_layout").fetchone()[0]
                assert (layout_after != layout_before) == (sequence >= 4)
                assert local_cache.total_changes - writes_before == len(expected_buckets) + int(sequence >= 4)
                assert {number: body for number, body in persisted_blocks() if number not in expected_buckets} == {
                    number: body for number, body in blocks_before if number not in expected_buckets}
                encoded_buckets.clear()
                with local_cache:
                    local_cache.execute("BEGIN IMMEDIATE")
                    assert write(local_cache, "reader:local:project-1", successor, encode, previous=cache_head) == cache_head
                assert encoded_buckets == []
                saved_blocks = persisted_blocks()
                with pytest.raises(ValueError, match="previous head binding"), local_cache:
                    local_cache.execute("BEGIN IMMEDIATE")
                    write(local_cache, "other-reader:local:project-1", successor, encode, previous=cache_head)
                with pytest.raises(ValueError, match="previous head"), local_cache:
                    local_cache.execute("BEGIN IMMEDIATE")
                    write(local_cache, "reader:local:project-1", successor, encode)
                assert persisted_blocks() == saved_blocks and encoded_buckets == []
                from costflow.services.project_bucket_hash import project_content_nodes

                complete_nodes = {node["row_key"]: node for node in project_content_nodes(successor)}
                def decode(protected):
                    return json.loads(zlib.decompress(protector.unprotect(protected)))
                with local_cache:
                    local_cache.execute("BEGIN")
                    restored_nodes, restored_index = read_nodes(
                        local_cache, "reader:local:project-1", cache_head, decode,
                        org_id=successor["org_id"], project_id=successor["project_id"])
                assert restored_nodes == complete_nodes
                assert restored_index.manifest() == successor.bucket_index.manifest()
                from costflow.services.project_fact_layout import (
                    project_layout,
                    restore_project_nodes,
                )

                layout = project_layout(successor)
                rebuilt = restore_project_nodes(restored_nodes, layout, org_id=successor["org_id"],
                    project_id=successor["project_id"], manifest=cache_head["manifest"])
                assert rebuilt == {key: value for key, value in successor.items() if key != "preferences"}
                with local_cache:
                    local_cache.execute("BEGIN")
                    assert read(local_cache, "reader:local:project-1", cache_head, decode,
                        org_id=successor["org_id"], project_id=successor["project_id"]) == rebuilt
                layout_bytes = local_cache.execute("SELECT payload FROM verified_project_layout").fetchone()[0]
                with pytest.raises(ValueError, match="layout binding mismatch"), local_cache:
                    local_cache.execute("BEGIN IMMEDIATE")
                    corrupt_layout = {"scope_key": "different-account", "layout": layout}
                    local_cache.execute("UPDATE verified_project_layout SET payload=?", (encode(corrupt_layout),))
                    read(local_cache, "reader:local:project-1", cache_head, decode,
                         org_id=successor["org_id"], project_id=successor["project_id"])
                assert local_cache.execute("SELECT payload FROM verified_project_layout").fetchone()[0] == layout_bytes
                bad_layout = json.loads(json.dumps(layout))
                bad_layout[1]["leaves"][1].pop()
                with pytest.raises(ValueError, match="authenticated content"):
                    restore_project_nodes(restored_nodes, bad_layout, org_id=successor["org_id"],
                        project_id=successor["project_id"], manifest=cache_head["manifest"])
                with pytest.raises(ValueError, match="coverage is incomplete"), local_cache:
                    local_cache.execute("BEGIN IMMEDIATE")
                    local_cache.execute("DELETE FROM verified_project_blocks WHERE bucket_id=0")
                    read_nodes(local_cache, "reader:local:project-1", cache_head, decode,
                               org_id=successor["org_id"], project_id=successor["project_id"])
                assert persisted_blocks() == saved_blocks
                with pytest.raises(ValueError, match="authenticated head"), local_cache:
                    local_cache.execute("BEGIN IMMEDIATE")
                    number = next(number for number, body in saved_blocks if decode(body)["nodes"])
                    body = decode(dict(saved_blocks)[number])
                    body["nodes"][0]["value"] = {"tampered": True}
                    local_cache.execute("UPDATE verified_project_blocks SET payload=? WHERE bucket_id=?",
                                        (encode(body), number))
                    read_nodes(local_cache, "reader:local:project-1", cache_head, decode,
                               org_id=successor["org_id"], project_id=successor["project_id"])
                assert persisted_blocks() == saved_blocks
                for number in item["content_delta"]["changed_bucket_hashes"]:
                    for key in successor.bucket_index.row_ids(int(number)):
                        assert successor.content_node(key) == complete_nodes[key]
                with pytest.raises(ScalarDeltaBaseMismatch):
                    verify_scalar_candidate_content(candidate, item, successor, operation_id=delta["operation_id"])
                assert await _rows(repository, packet_sql) == original_packets
                assert current.delta_sequence == sequence - 1
                current = successor
            assert current.leaf("published-1-0")["remark"] == "Second note"
            assert str(current.leaf("published-1-0")["split_amount"]) == "35.75"
            assert original.delta_sequence == 0
        finally:
            if local_cache is not None:
                local_cache.close()
            await repository._pool.close()

    _run_async(scenario())


def test_note_committed_during_packet_preparation_supersedes_old_display(postgres_dsn, monkeypatch):
    import business_api.project_facts_publication as publication
    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        entered, release = asyncio.Event(), asyncio.Event()
        original_prepare = publication.prepare_project_facts
        running = None

        async def pause(*args, **kwargs):
            result = await original_prepare(*args, **kwargs)
            entered.set()
            await release.wait()
            return result

        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                        before=FinancialLeafBaseline({}, 0))
                    await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
            state_before = _status(postgres_dsn)
            assert _admit(postgres_dsn) == "pending"
            monkeypatch.setattr(publication, "prepare_project_facts", pause)
            running = asyncio.create_task(repository.run_queued_compute_jobs(max_jobs=1))
            await asyncio.wait_for(entered.wait(), 10)
            body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="published-1-0",
                client_mutation_id=uuid.uuid4().hex, expected_revision=1,
                payload={"project_id": "project-1", "field_key": "remark", "new_value": "Newer than prepared packet"})
            await repository.commit_mutation(body, user=UserContext(user_id="test", role="super_admin"),
                impact=ImpactGraph().resolve("update", "split_row"), operation_id=uuid.uuid4().hex,
                diagnostics_id="interleaved-display")
            release.set()
            run = await asyncio.wait_for(running, 15)
            assert run.failed == 0, run.model_dump()
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
            assert await _rows(repository, "select project_id from business_project_runtime_snapshots") == []
            state_after = _status(postgres_dsn)
            assert state_after["financial_values"] == state_before["financial_values"]
            assert state_after["input_hash"] == state_before["input_hash"]
            assert state_after["display_revision"] > state_before["display_revision"]
            monkeypatch.setattr(publication, "prepare_project_facts", original_prepare)
            assert _admit(postgres_dsn) == "pending"
            run = await repository.run_queued_compute_jobs(max_jobs=1)
            assert run.completed == 1 and run.failed == 0, run.model_dump()
            facts, _, _, _ = _read_clients(postgres_dsn)
            assert next(row for row in facts["leaves"] if row["row_id"] == body.entity_id)["remark"] == "Newer than prepared packet"
        finally:
            release.set()
            if running is not None and not running.done():
                await asyncio.wait_for(running, 15)
            await repository._pool.close()

    _run_async(scenario())


def test_scalar_receipt_contains_recomputed_saved_ledger_annotation(postgres_dsn, monkeypatch):
    from dataclasses import asdict

    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest
    from costflow.services.financial_ledger import MATCHED, MISMATCH, RULE_VERSION, PaymentLine

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                        before=FinancialLeafBaseline({}, 0))
                    await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
            user = UserContext(user_id="test", role="super_admin", project_ids=["project-1"])
            line = PaymentLine(uuid.uuid4().hex, "Payments", 3, "-50", flow_no="2026083101",
                               payee="Recipient A", payment_date="2026-08-31")
            preview = await repository.preview_financial_ledger({"project_id": "project-1", "rule_version": RULE_VERSION,
                "currency": "USD", "currency_confirmed": True, "mode": "complete", "lines": [asdict(line)]}, user=user)
            assert not preview["blocked"]
            command = MutationDryRunRequest(operation="upsert", entity_type="financial_ledger", entity_id="project-1",
                base_revision=preview["revision"], client_mutation_id=uuid.uuid4().hex,
                payload={**preview["request"], "preview_hash": preview["preview_hash"]})
            await repository.commit_mutation(command, user=user, impact=ImpactGraph().resolve("upsert", "financial_ledger"),
                operation_id=command.client_mutation_id, diagnostics_id="scalar-ledger-setup")
            run = await repository.run_queued_compute_jobs(max_jobs=5)
            assert run.items and all(item.status == "succeeded" for item in run.items), run.model_dump()
            before = (await _rows(repository, "select status,flow_amount from business_financial_ledger_comparisons "
                                  "where row_id='published-1-0' and is_deleted=0"))[0]
            assert before["status"] == MATCHED and before["flow_amount"] == 50
            peer_before = await _rows(repository, "select status,flow_amount,xmin::text as physical "
                                      "from business_financial_ledger_comparisons where row_id='published-2-0' and is_deleted=0")
            assert len(peer_before) == 1
            comparison_sql = ("select row_kind,row_id,status,ledger_amount,flow_amount,line_refs,project_names,reason "
                              "from business_financial_ledger_comparisons where project_id='project-1' and is_deleted=0")
            comparisons_before = await _rows(repository, comparison_sql)
            _admit(postgres_dsn, "project-1")
            materialized = await repository.run_queued_compute_jobs(max_jobs=1)
            assert materialized.completed == 1 and not materialized.failed
            base_facts, _, _, _ = _read_clients(postgres_dsn)
            from business_api.project_analysis_outputs import _build_with_transaction_reader
            from business_api.widget_projections import _dynamic_events
            from costflow.services.project_fact_payment import (
                project_leaf_payment_events,
                project_payment_facts,
            )
            from costflow.services.project_facts import _unpack_project_scope

            async def sql_payment_events():
                async with repository._pool.connection() as connection:
                    async with connection.cursor() as cursor:
                        values = await _build_with_transaction_reader(cursor, lambda fetchall: _dynamic_events(
                            fetchall, org_id="local", project_ids=("project-1",)))
                return sorted([[project, code, paid.isoformat(), amount] for project, code, paid, amount in values])

            assert base_facts["payment_facts"]["flow_events_schema"] == "project_leaf_payment.v1"
            flow_revision = (await _rows(repository, "select max(output_revision) as revision from business_flow_projection_outputs"))[0]["revision"]
            assert base_facts["presentation_context"]["native"]["scope_status_flow_identity"]["flow_projection_revision"] == str(flow_revision)
            assert sorted(project_payment_facts(base_facts)["events"]) == await sql_payment_events()
            assert "ledger_comparisons" in base_facts["scope"]
            assert all("ledger_comparison" not in leaf for leaf in base_facts["leaves"])
            edit = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="published-1-0",
                expected_revision=1, client_mutation_id=uuid.uuid4().hex,
                payload={"project_id": "project-1", "field_key": "split_amount", "new_value": "35.75"})
            import business_api.financial_edit as scalar_publication

            publish = scalar_publication.publish_scalar_edit
            publications = []

            async def capture_publication(*args, **kwargs):
                publication = await publish(*args, **kwargs)
                publications.append(publication)
                return publication

            monkeypatch.setattr(scalar_publication, "publish_scalar_edit", capture_publication)
            import business_api.postgres_repository as mutation_repository

            root_sql = "select project_id,manifest,delta_sequence,edit_metadata from business_project_content_heads order by project_id"
            root_before = await _rows(repository, root_sql)
            finance_sql = "select project_id,financial_revision from business_project_financial_heads order by project_id"
            finance_before = await _rows(repository, finance_sql)
            leaf_sql = "select to_jsonb(leaf) as body from business_flow_projection_leaf_rows leaf where row_id='published-1-0'"
            leaf_before = await _rows(repository, leaf_sql)
            append_event = mutation_repository._append_change_event

            async def fail_after_event(*args, **kwargs):
                await append_event(*args, **kwargs)
                raise RuntimeError("injected outbox failure after complete amount root")

            with monkeypatch.context() as failure:
                failure.setattr(mutation_repository, "_append_change_event", fail_after_event)
                with pytest.raises(RuntimeError, match="after complete amount root"):
                    await repository.commit_mutation(edit, user=user, impact=ImpactGraph().resolve("update", "split_row"),
                        operation_id=edit.client_mutation_id, diagnostics_id="scalar-ledger-rollback")
            assert publications[0]["content_deltas"]["project-1"]["target_delta_sequence"] == 1
            assert await _rows(repository, root_sql) == root_before
            assert await _rows(repository, finance_sql) == finance_before
            assert await _rows(repository, leaf_sql) == leaf_before
            assert not await _rows(repository, "select event_id from business_change_events where operation_id=%s", (edit.client_mutation_id,))
            publications.clear()
            result = await repository.commit_mutation(edit, user=user, impact=ImpactGraph().resolve("update", "split_row"),
                operation_id=edit.client_mutation_id, diagnostics_id="scalar-ledger-edit")
            assert not result.queued_jobs
            updated_leaf = result.authoritative["committed_delta"]["projects"]["project-1"]["normalized_presentation_leaf"]
            prior_flows = _unpack_project_scope(base_facts, "project-1")["flows"]
            updated_flows = [updated_leaf if row["row_id"] == updated_leaf["row_id"] else row for row in prior_flows]
            updated_events = [[project, code, paid.isoformat(), amount] for project, code, paid, amount
                              in project_leaf_payment_events(updated_flows, project_id="project-1")]
            assert sorted(updated_events + base_facts["payment_facts"]["events"]) == await sql_payment_events()
            from costflow.services.scalar_edit_delta import (
                apply_financial_values,
                apply_scalar_project_leaves,
                attach_scalar_flow_identity,
                attach_scalar_presentation,
            )

            committed = result.authoritative["committed_delta"]["projects"]["project-1"]
            financial_candidate = apply_financial_values(base_facts["scope"]["project_financial_rows"][0]["values"],
                committed["financial"], org_id="local", project_id="project-1")
            financial_candidate = attach_scalar_presentation(financial_candidate, committed, base_facts["scope"])
            financial_candidate = apply_scalar_project_leaves(financial_candidate, committed, base_facts)
            financial_candidate = attach_scalar_flow_identity(financial_candidate, committed, base_facts)
            from costflow.services.scalar_edit_delta import (
                assemble_scalar_project_candidate,
                attach_scalar_project_authority,
                attach_scalar_supplier_masters,
            )

            financial_candidate = attach_scalar_supplier_masters(financial_candidate, committed, base_facts)
            financial_candidate = attach_scalar_project_authority(financial_candidate, committed, base_facts)
            financial_candidate = assemble_scalar_project_candidate(financial_candidate, committed, base_facts)
            server_metadata = publications[0]["metadata_changes"]["project-1"]
            assert server_metadata["base_root"] == base_facts["bucket_manifest"]["root"]
            assert {key: value for key, value in server_metadata.items() if key != "base_root"} == financial_candidate.metadata_changes
            candidate_facts = financial_candidate.project_facts
            assert candidate_facts is not None and "bucket_manifest" not in candidate_facts
            import json

            from costflow.services.project_bucket_hash import project_content_nodes

            base_nodes = {row["row_key"]: row for row in project_content_nodes(base_facts)}
            target_nodes = {row["row_key"]: row for row in project_content_nodes(candidate_facts)}
            for name, categories in (("financial_node_changes", {"financial", "financial_fact"}),
                                     ("comparison_node_changes", {"comparison"}),
                                     ("leaf_node_changes", {"source", "leaf"})):
                def selected(key, categories=categories, name=name):
                    parts = json.loads(key)
                    return (parts[0] in categories or (name == "comparison_node_changes" and
                        parts == ["scope", "ledger_comparison_hash"]) or (name == "leaf_node_changes" and
                        parts[:2] == ["authority", "cost_code"]))
                expected_upserts = {key: row for key, row in target_nodes.items()
                                    if selected(key) and row != base_nodes.get(key)}
                expected_deletes = {key for key in base_nodes.keys() - target_nodes.keys() if selected(key)}
                expected_before = {key: base_nodes[key] for key in expected_upserts.keys() | expected_deletes if key in base_nodes}
                node_changes = publications[0][name]["project-1"]
                assert {row["row_key"]: row for row in node_changes["upserts"]} == expected_upserts
                assert set(node_changes["deletes"]) == expected_deletes
                assert {row["row_key"]: row for row in node_changes["before_nodes"]} == expected_before
            groups = [publications[0][name]["project-1"] for name in
                      ("financial_node_changes", "comparison_node_changes", "leaf_node_changes", "metadata_changes")]
            assert {row["row_key"]: row for group in groups for row in group["upserts"]} == {
                key: row for key, row in target_nodes.items() if row != base_nodes.get(key)}
            assert {key for group in groups for key in group.get("deletes", [])} == base_nodes.keys() - target_nodes.keys()
            from costflow.services.project_bucket_hash import project_bucket_index

            content_delta = committed["content_delta"]
            assert content_delta["base_root"] == base_facts["bucket_manifest"]["root"]
            assert content_delta["target_root"] == project_bucket_index(candidate_facts).root
            assert content_delta["target_delta_sequence"] == 1
            assert content_delta["base_publication_revision"] == int(base_facts["revision"])
            content_head = (await _rows(repository, "select manifest,delta_sequence,edit_metadata from "
                "business_project_content_heads where project_id='project-1'"))[0]
            assert content_head["manifest"] == project_bucket_index(candidate_facts).manifest()
            assert content_head["delta_sequence"] == 1
            assert content_head["edit_metadata"] == financial_candidate.metadata_changes["metadata"]
            retried = await repository.commit_mutation(edit, user=user, impact=ImpactGraph().resolve("update", "split_row"),
                operation_id=edit.client_mutation_id, diagnostics_id="scalar-ledger-retry")
            assert retried.authoritative == result.authoritative
            assert len(publications) == 1
            assert (await _rows(repository, "select manifest,delta_sequence,edit_metadata from "
                "business_project_content_heads where project_id='project-1'"))[0] == content_head
            binding_revision = committed["project_binding"]["project_revision"]
            stored_financial = (await _rows(repository, "select values,output_revision from "
                "business_project_financial_current_read where project_id='project-1'"))[0]
            assert binding_revision == stored_financial["output_revision"]
            assert candidate_facts["scope"]["project_financial_rows"] == [
                {"project_id": "project-1", **stored_financial}]
            assert candidate_facts["revision"] == str(binding_revision)
            assert candidate_facts["component_revisions"]["flow"] == committed["project_binding"]["flow_revision"]
            # Exercise all real display builders on the assembled inputs. The
            # local digest below is test-only, not a server activation receipt.
            from costflow.services.project_fact_views import build_project_view_native
            from costflow.services.project_facts import project_facts_content_hash

            digest = project_facts_content_hash(candidate_facts)
            candidate_views = {view: build_project_view_native(candidate_facts, view, expected_hash=digest,
                expected_org_id="local", expected_project_id="project-1") for view in
                ("cost_code", "fee_category", "supplier", "payment", "cost_summary_detail")}
            assert candidate_views["cost_summary_detail"]["rows"][0]["values"]["csd_cost"] == 130.75
            assert sorted(project_payment_facts(candidate_facts)["events"]) == await sql_payment_events()
            assert next(row for row in _unpack_project_scope(candidate_facts, "project-1")["flows"]
                        if row["row_id"] == edit.entity_id)["split_amount"] == "35.75"
            assert "bucket_manifest" in base_facts
            with pytest.raises(TypeError):
                candidate_facts["scope"]["project_financial_rows"][0]["output_revision"] = 0
            binding = committed["presentation_authority"]
            assert financial_candidate.authority["cost_code"][binding["row_key"]] == binding["descriptor"]
            for key, header in committed["scope_header_authority"].items():
                assert financial_candidate.authority["cost_code"][key] == header
                assert header["editable_fields"] == [] and header["field_mutations"] == {}
            assert financial_candidate.flow_identity["flow_count"] == base_facts["presentation_context"]["native"]["scope_status_flow_identity"]["flow_count"]
            assert financial_candidate.flow_identity["flow_projection_revision"] == committed["flow_identity_delta"]["target_revision"]
            changed = next(row for row in financial_candidate.project_leaves if row["row_id"] == edit.entity_id)
            assert changed["split_amount"] == updated_leaf["split_amount"]
            assert "ledger_comparison" not in changed
            assert financial_candidate.source_records[changed["source_index"]] == committed["source_record"]
            annotation = result.authoritative["committed_delta"]["projects"]["project-1"]["normalized_presentation_leaf"]["ledger_comparison"]
            stored = (await _rows(repository, "select row_kind,row_id,status,ledger_amount,flow_amount,line_refs,project_names,reason "
                                  "from business_financial_ledger_comparisons where row_id='published-1-0' and is_deleted=0"))[0]
            for key in ("ledger_amount", "flow_amount"):
                stored[key] = str(stored[key]) if stored[key] is not None else None
            assert annotation == stored
            assert annotation["status"] == MISMATCH and annotation["flow_amount"] == "60.75"
            assert annotation["ledger_amount"] == "50.00"
            from business_api.ledger_projection import comparison_content_hash
            from costflow.services.scalar_edit_delta import verified_scalar_delta

            delta = result.authoritative["committed_delta"]["projects"]["project-1"]["ledger_comparison_delta"]
            assert delta["base_hash"] == comparison_content_hash(comparisons_before)
            assert delta["target_hash"] == comparison_content_hash(await _rows(repository, comparison_sql))
            assert {row["row_id"] for row in delta["upserts"]} == {"published-1-0", "published-1-1"}
            assert delta["deletes"] == []
            from costflow.services.scalar_edit_delta import apply_comparison_delta

            candidate_comparisons = apply_comparison_delta(base_facts["scope"]["ledger_comparisons"], delta)
            assert comparison_content_hash(candidate_comparisons) == delta["target_hash"]
            assert {row["row_id"] for row in candidate_comparisons} == {row["row_id"] for row in comparisons_before}
            from business_api.change_events import PostgresChangeEventStore

            events = PostgresChangeEventStore(postgres_dsn, connection_pool=repository._pool)
            page = await events.list_events(scope_key="project-1")
            event = next(event for event in page.items if event.audit_id == result.audit_id)
            verified_scalar_delta(event.authoritative, event.content_hash, client_mutation_id=edit.client_mutation_id)
            assert event.authoritative["committed_delta"]["projects"]["project-1"]["ledger_comparison_delta"] == delta
            assert await _rows(repository, "select status,flow_amount,xmin::text as physical "
                               "from business_financial_ledger_comparisons where row_id='published-2-0' and is_deleted=0") == peer_before
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize(("field", "value", "expected_cost", "changed_projects", "outbox_failure"), [
    ("split_amount", "35.75", 130.75, ["project-1"], False),
    ("split_amount", "35.75", 130.75, ["project-1"], True),
    ("recognized_cost_code", "01-01-0000", 120, ["project-1"], False),
    ("recognized_vendor_name", "Recipient B", 120, [], False),
    ("recognized_vendor_name", "Recipient D", 120, [], False),
    ("recognized_vendor_name", "Recipient B", 120, [], True),
    ("include_in_dynamic", "no", 95, ["project-1"], False),
    ("include_in_dynamic", "no", 95, ["project-1"], True),
    ("remark", "Scalar note", 120, [], False),
    ("remark", "Scalar note", 120, [], True),
    ("attributed_contract", "", 120, [], False),
    ("recognized_project_name", "Independent project", 95, ["deferred-peer", "project-1"], False),
])
def test_atomic_scalar_repository_commit_and_idempotent_retry(
        postgres_dsn, monkeypatch, field, value, expected_cost, changed_projects, outbox_failure,
        record_testsuite_property):
    import json
    import time

    import business_api.postgres_repository as repository_module
    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest
    from scripts.phase9_projection_performance_collect import (
        _RunSqlObserver,
        measure_database_roundtrip,
    )

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            if field == "recognized_vendor_name" and value == "Recipient D":
                async with repository._pool.connection() as conn:
                    await conn.execute("insert into cloud_vendor_master(org_id,vendor_id,vendor_name) "
                                       "values('local','D','Recipient D')")

            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                        before=FinancialLeafBaseline({}, 0))
                    await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
            before = await _rows(repository, "select project_id,financial_revision from business_project_financial_heads order by project_id")
            peers_before = await _rows(repository, "select row_id,split_amount,xmin::text as physical "
                "from business_flow_projection_leaf_rows where row_id<>'published-1-0' order by row_id")
            values_before = {row["project_id"]: row["values"] for row in await _rows(repository,
                "select project_id,values from business_project_financial_current_read")}
            base_facts = None
            if field in {"split_amount", "recognized_cost_code", "remark", "attributed_contract",
                         "recognized_vendor_name", "include_in_dynamic"}:
                _admit(postgres_dsn)
                materialized = await repository.run_queued_compute_jobs(max_jobs=1)
                assert materialized.completed == 1 and not materialized.failed
                base_facts, _, _, _ = _read_clients(postgres_dsn)
                from costflow.services.project_fact_store import ProjectFactStore

                base_facts = ProjectFactStore(base_facts)
            body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="published-1-0",
                client_mutation_id=uuid.uuid4().hex, expected_revision=1,
                payload={"project_id": "project-1", "field_key": field, "new_value": value,
                         **({"expected_assignment_revision": 0} if field == "attributed_contract" else {})})
            kwargs = {"user": UserContext(user_id="test", role="super_admin"),
                      "impact": ImpactGraph().resolve("update", "split_row"),
                      "operation_id": uuid.uuid4().hex, "diagnostics_id": "scalar-repository-test"}
            input_sql = ("select scope_key,input_revision from business_dependency_revisions "
                         "where org_id='local' and input_revision>0 order by scope_key")
            input_before = await _rows(repository, input_sql)
            if outbox_failure:
                content_sql = "select project_id,manifest,delta_sequence,last_operation_id from business_project_content_heads order by project_id"
                nodes_sql = "select project_id,node_key,node_hash,xmin::text as physical from business_project_content_nodes order by project_id,node_key"
                content_before = await _rows(repository, content_sql)
                nodes_before = await _rows(repository, nodes_sql)
                display_before = await _rows(repository, "select scope_key,revision from business_dependency_revisions "
                    "where scope_key like %s order by scope_key", ("project-display:%",))
                async def reject_event(*args, **kwargs):
                    raise RuntimeError("injected scalar outbox failure")
                monkeypatch.setattr(repository_module, "_append_change_event", reject_event)
                with pytest.raises(RuntimeError, match="injected scalar outbox failure"):
                    await repository.commit_mutation(body, **kwargs)
                assert await _rows(repository, input_sql) == input_before
                assert await _rows(repository, "select project_id,financial_revision from business_project_financial_heads order by project_id") == before
                assert await _rows(repository, content_sql) == content_before
                assert await _rows(repository, nodes_sql) == nodes_before
                assert await _rows(repository, "select row_id from split_rows where row_id='published-1-0'") == []
                assert await _rows(repository, "select scope_key,revision from business_dependency_revisions "
                    "where scope_key like %s order by scope_key", ("project-display:%",)) == display_before
                assert await _rows(repository, "select output_revision from business_flow_projection_outputs where output_revision>1") == []
                assert await _rows(repository, "select audit_id from business_mutations where entity_type='split_row'") == []
            else:
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        database_roundtrip = await measure_database_roundtrip(cur)
                async with repository._pool.connection() as footer_conn:
                    async with footer_conn.cursor() as footer_cur:
                        from business_api.project_analysis_outputs import (
                            _build_with_transaction_reader,
                        )

                        footer_projects = ("project-1", "deferred-peer") if field == "recognized_project_name" else ("project-1",)
                        footer_before = await _build_with_transaction_reader(footer_cur, lambda fetchall:
                            {project: PostgresReadModelProvider("", query_runner=fetchall, query_runner_trust_jsonb=True)
                                .read_complete_flow_projection_at_event(project_ids=(project,), event_sequence=0)["authoritative_footer"]["values"]
                             for project in footer_projects})
                transaction_metrics = {}
                original_transaction = repository._commit_mutation_in_transaction
                async def observe_transaction(cur, *args, **options):
                    observed = _RunSqlObserver(cur)
                    began = time.perf_counter_ns()
                    try:
                        return await original_transaction(observed, *args, **options)
                    finally:
                        transaction_metrics.update(
                            business_transaction_body_ms=(time.perf_counter_ns() - began) / 1_000_000,
                            sql_statement_count=observed.statement_count, sql_statement_ms=observed.statement_ms)
                repository._commit_mutation_in_transaction = observe_transaction
                began = time.perf_counter_ns()
                try:
                    result = await repository.commit_mutation(body, **kwargs)
                finally:
                    repository._commit_mutation_in_transaction = original_transaction
                record_testsuite_property("atomic_scalar_operation", json.dumps({
                    "field": field, "operation_id": kwargs["operation_id"],
                    "repository_commit_ms": (time.perf_counter_ns() - began) / 1_000_000,
                    "database_roundtrip_probe": database_roundtrip, **transaction_metrics}))
                assert result.queued_jobs == [] and result.event_sequence > 0
                if base_facts is not None:
                    from costflow.services.project_bucket_hash import (
                        project_bucket_index,
                        project_manifest_from_receipt,
                    )
                    from costflow.services.scalar_edit_delta import (
                        apply_financial_values,
                        apply_scalar_project_leaves,
                        assemble_scalar_project_candidate,
                        attach_scalar_flow_identity,
                        attach_scalar_presentation,
                        attach_scalar_project_authority,
                        attach_scalar_supplier_masters,
                        retain_financial_values,
                        verify_scalar_candidate_content,
                    )

                    item = result.authoritative["committed_delta"]["projects"]["project-1"]
                    baseline = base_facts["scope"]["project_financial_rows"][0]["values"]
                    if "financial" in item:
                        candidate = apply_financial_values(baseline, item["financial"], org_id="local", project_id="project-1")
                    else:
                        candidate = retain_financial_values(baseline, item["unchanged_financial_ref"], org_id="local", project_id="project-1")
                    candidate = attach_scalar_presentation(candidate, item, base_facts["scope"])
                    candidate = apply_scalar_project_leaves(candidate, item, base_facts)
                    candidate = attach_scalar_flow_identity(candidate, item, base_facts)
                    candidate = attach_scalar_supplier_masters(candidate, item, base_facts)
                    candidate = attach_scalar_project_authority(candidate, item, base_facts)
                    candidate = assemble_scalar_project_candidate(candidate, item, base_facts)
                    from dataclasses import replace

                    from costflow.services.flow_row_store import freeze_flow_value

                    def no_full_root_scan(*args, **kwargs):
                        raise AssertionError("scalar verification must use the cached index")
                    with monkeypatch.context() as index_guard:
                        index_guard.setattr("costflow.services.project_bucket_hash.project_content_nodes", no_full_root_scan)
                        candidate = verify_scalar_candidate_content(candidate, item, base_facts,
                            operation_id=result.authoritative["committed_delta"]["operation_id"])
                        bad_leaves = list(candidate.project_facts["leaves"])
                        position = base_facts.leaf_positions[body.entity_id]
                        bad_leaves[position] = {**bad_leaves[position], "remark": "Not the committed value"}
                        bad = replace(candidate, project_facts=freeze_flow_value({**candidate.project_facts, "leaves": bad_leaves}))
                        with pytest.raises(ValueError):
                            verify_scalar_candidate_content(bad, item, base_facts,
                                operation_id=result.authoritative["committed_delta"]["operation_id"])
                    if field in {"recognized_vendor_name", "include_in_dynamic"}:
                        supplier_ids = {row["vendor_id"] for row in candidate.supplier_masters}
                        assert "A" in supplier_ids, "the untouched active sibling retains supplier A"
                        assert supplier_ids == ({"A", "B", "D"} if value == "Recipient D" else {"A", "B"})
                    assert candidate.content_index is not None
                    assert candidate.project_facts is not None
                    assert item["content_delta"]["base_root"] == base_facts["bucket_manifest"]["root"]
                    assert item["content_delta"]["target_root"] == project_bucket_index(candidate.project_facts).root
                    assert item["content_delta"]["target_delta_sequence"] == 1
                    receipt_manifest = project_manifest_from_receipt(item["content_delta"], base_facts["bucket_manifest"],
                        org_id="local", project_id="project-1",
                        operation_id=result.authoritative["committed_delta"]["operation_id"],
                        publication_revision=int(base_facts["revision"]), delta_sequence=0)
                    assert receipt_manifest == project_bucket_index(candidate.project_facts).manifest()
                    assert candidate.content_index.manifest() == receipt_manifest
                    stored_root = (await _rows(repository, "select manifest from business_project_content_heads "
                        "where project_id='project-1'"))[0]["manifest"]
                    assert stored_root == project_bucket_index(candidate.project_facts).manifest()
                    if field == "remark":
                        assert item["dictionary_refs"] == base_facts["dictionary_refs"]
                        original_leaf = next(row for row in base_facts["leaves"] if row["row_id"] == body.entity_id)
                        assert item["normalized_presentation_leaf"]["recognized_cost_code_description"] == original_leaf["recognized_cost_code_description"]
                        assert await _rows(repository, "select project_id,financial_revision from business_project_financial_heads order by project_id") == before
                assert result.authoritative["financial_commit"]["changed_project_ids"] == changed_projects
                assert result.authoritative["financial_commit"]["flow_revision"] == 2
                assert len(json.dumps(result.model_dump(mode="json")).encode()) < 128 * 1024
                input_after_commit = await _rows(repository, input_sql)
                assert input_after_commit != input_before
                previous_inputs = {row["scope_key"]: row["input_revision"] for row in input_before}
                committed_inputs = {row["scope_key"]: row["input_revision"] for row in input_after_commit}
                assert committed_inputs["project:project-1"] == previous_inputs.get("project:project-1", 0) + 1
                replay = await repository.commit_mutation(body, **{**kwargs, "operation_id": uuid.uuid4().hex})
                assert await _rows(repository, input_sql) == input_after_commit
                assert replay.authoritative == result.authoritative and replay.event_sequence == result.event_sequence
                assert replay.audit_id == result.audit_id and replay.queued_jobs == []
                assert len(await _rows(repository, "select audit_id from business_mutations where entity_type='split_row'")) == 1
                assert len(await _rows(repository, "select event_id from business_change_events where entity_type='split_row'")) == (2 if field == "recognized_project_name" else 1)
                assert len(await _rows(repository, "select output_revision from business_flow_projection_outputs where output_revision>1")) == 1
                current = (await _rows(repository, "select values from business_project_financial_current_read where project_id='project-1'"))[0]["values"]
                assert current["summary_incurred_cost"] == expected_cost
                if field == "recognized_project_name":
                    peer = (await _rows(repository, "select values from business_project_financial_current_read where project_id='deferred-peer'"))[0]["values"]
                    assert peer["summary_incurred_cost"] == 25
                assert _status(postgres_dsn)["state"] == "ready"
                from business_api.change_events import (
                    PostgresChangeEventStore,
                    canonical_content_hash,
                )

                delta = result.authoritative["committed_delta"]
                events = PostgresChangeEventStore(postgres_dsn, connection_pool=repository._pool)
                for project, project_delta in delta["projects"].items():
                    page = await events.list_events(scope_key=project)
                    event = next(item for item in page.items if item.audit_id == result.audit_id)
                    event_delta = event.authoritative["committed_delta"]
                    assert event_delta["flow_publication"] == delta["flow_publication"]
                    expected_event_project = dict(project_delta)
                    assert project_delta["flow_identity_delta"]["record_count_delta"] == (
                        1 if field == "recognized_project_name" and project == "deferred-peer" else 0)
                    if expected_event_project.get("deleted_leaf_ids"):
                        expected_event_project.pop("source_record", None)
                    assert event_delta == {**delta, "projects": {project: expected_event_project}}
                    assert canonical_content_hash(event.authoritative) == event.content_hash
                    assert event_delta["client_mutation_id"] == body.client_mutation_id
                    from costflow.services.scalar_edit_delta import verified_scalar_delta

                    verified_scalar_delta(event.authoritative, event.content_hash, client_mutation_id=body.client_mutation_id)
                    rollup = project_delta["flow_rollup_after"]
                    if rollup is not None:
                        assert rollup["recognized_project_id"] == project
                        for key, invalid in (("recognized_project_id", "another-project"), ("row_count", 0),
                                             ("output_revision", delta["flow_publication"]["output_revision"] + 1)):
                            wrong_rollup = json.loads(json.dumps(event.authoritative))
                            wrong_rollup["committed_delta"]["projects"][project]["flow_rollup_after"][key] = invalid
                            with pytest.raises(ValueError, match="scalar FLOW rollup"):
                                verified_scalar_delta(wrong_rollup, canonical_content_hash(wrong_rollup))
                    async with repository._pool.connection() as rollup_conn:
                        async with rollup_conn.cursor() as rollup_cur:
                            from business_api.project_analysis_outputs import (
                                _build_with_transaction_reader,
                            )

                            reference_flow = await _build_with_transaction_reader(rollup_cur, lambda fetchall, project=project:
                                PostgresReadModelProvider("", query_runner=fetchall, query_runner_trust_jsonb=True)
                                    .read_complete_flow_projection_at_event(project_ids=(project,), event_sequence=0))
                    assert rollup == next((row for row in reference_flow["rollups"] if row["recognized_project_id"] == project), None)
                    from decimal import Decimal

                    footer_delta = project_delta["flow_footer_delta"]
                    for key in ("flow_amount", "split_amount"):
                        assert Decimal(str(footer_before[project][key])) + Decimal(footer_delta[key]) == Decimal(
                            str(reference_flow["authoritative_footer"]["values"][key]))
                    for key, invalid in (("project_id", "another-project"), ("leaf_count_delta", 3), ("split_amount", "1.001")):
                        wrong_footer = json.loads(json.dumps(event.authoritative))
                        wrong_footer["committed_delta"]["projects"][project]["flow_footer_delta"][key] = invalid
                        with pytest.raises(ValueError, match="scalar FLOW footer"):
                            verified_scalar_delta(wrong_footer, canonical_content_hash(wrong_footer))
                    for key, invalid in (("output_revision", delta["flow_publication"]["output_revision"] + 1),
                                         ("generated_at", "2026-09-14T00:00:00")):
                        wrong_publication = json.loads(json.dumps(event.authoritative))
                        wrong_publication["committed_delta"]["flow_publication"][key] = invalid
                        with pytest.raises(ValueError, match="scalar FLOW publication"):
                            verified_scalar_delta(wrong_publication, canonical_content_hash(wrong_publication))
                    flow_change = event_delta["projects"][project]["flow_leaf_change"]
                    assert flow_change["row_id"] == body.entity_id
                    if project_delta["deleted_leaf_ids"]:
                        assert flow_change["upsert"] is None and flow_change["target_row_hash"] is None
                    else:
                        assert flow_change["upsert"]["values"]["recognized_project_id"] == project
                        from business_api.contract_candidates import contract_candidate_catalog
                        from business_api.runtime_snapshots import normalize_runtime_snapshot

                        provider = PostgresReadModelProvider(postgres_dsn)
                        try:
                            complete_flow = provider.read_complete_flow_projection_at_event(project_ids=(project,), event_sequence=0)
                            catalog = contract_candidate_catalog(provider.contract_ledger(project_ids=(project,)))
                            complete_rows = normalize_runtime_snapshot("flow", complete_flow,
                                candidate_sources={"contract_ledger": catalog})["rows"]
                            reference = next(row for row in complete_rows if row["row_key"] == body.entity_id)
                            assert flow_change["upsert"] == reference
                            assert flow_change["target_row_hash"] == canonical_content_hash(reference)
                        finally:
                            provider.close()
                    tampered = json.loads(json.dumps(event.authoritative))
                    tampered["committed_delta"]["projects"][project]["flow_leaf_change"]["row_id"] = "other-leaf"
                    with pytest.raises(ValueError, match="FLOW image identity"):
                        verified_scalar_delta(tampered, canonical_content_hash(tampered))
                    wrong_scope = json.loads(json.dumps(event.authoritative))
                    wrong_scope["committed_delta"]["projects"][project]["flow_leaf_change"]["normalization_scope"]["scope_key"] = "__org__"
                    with pytest.raises(ValueError, match="FLOW image identity"):
                        verified_scalar_delta(wrong_scope, canonical_content_hash(wrong_scope))
                    if field == "recognized_project_name" and project == "project-1":
                        assert project_delta["upserted_leaves"] == []
                        assert project_delta["deleted_leaf_ids"] == [body.entity_id]
                        assert "Independent project" not in json.dumps(event.authoritative)
                        assert "deferred-peer" not in json.dumps(event.authoritative)
                    if project_delta["upserted_leaves"]:
                        leaf = project_delta["upserted_leaves"][0]
                        from business_api.analysis_projections import read_cost_scope_flow_rows
                        from business_api.project_analysis_outputs import (
                            _build_with_transaction_reader,
                        )

                        async with repository._pool.connection() as display_conn:
                            async with display_conn.cursor() as display_cur:
                                complete_rows = await _build_with_transaction_reader(display_cur, lambda fetchall, project=project:
                                    read_cost_scope_flow_rows(fetchall, org_id="local", project_ids=(project,),
                                                              include_non_dynamic=True))
                        display = project_delta["presentation_leaf"]
                        assert project_delta["presentation_schema"] == "project_flow_input.v1"
                        expected_display = next(row for row in complete_rows if row["row_id"] == body.entity_id)
                        assert canonical_content_hash(display) == canonical_content_hash(expected_display)
                        assert display["row_revision"] == int(result.revision)
                        assert display["source_key"] == leaf["source_key"]
                        assert display["record_key"] == leaf["record_key"]
                        assert "raw_json" not in display
                        authority = project_delta["presentation_authority"]
                        descriptor = authority["descriptor"]
                        assert authority["schema_version"] == "project_leaf_authority.v1"
                        assert descriptor["entity_id"] == authority["row_key"]
                        assert descriptor["field_mutations"][field]["entity_id"] == body.entity_id
                        assert descriptor["row_revision"] == int(result.revision)
                        assert "flow_amount" not in descriptor["field_mutations"]
                        assert descriptor["field_mutations"]["attributed_contract"]["entity_type"] == "split_row"
                        if field == "split_amount":
                            async with repository._pool.connection() as display_conn:
                                async with display_conn.cursor() as display_cur:
                                    absent = await _build_with_transaction_reader(display_cur, lambda fetchall:
                                        read_cost_scope_flow_rows(fetchall, org_id="local", project_ids=("project-1",),
                                            leaf_identity=("missing-source", "missing-record", body.entity_id),
                                            include_non_dynamic=True))
                            assert absent == [], "A row ID cannot bypass the supplied source identity"
                        assert leaf["project_id"] == project and leaf["cost_code_description"] == "Labor"
                        assert leaf["is_user_modified"]
                        assert project_delta["base_leaf_revision"] == (None if project == "deferred-peer" else 1)
                        if field == "recognized_vendor_name":
                            assert leaf["supplier_name"] == value
                        if field in {"recognized_vendor_name", "recognized_project_name", "include_in_dynamic"}:
                            from business_api.analysis_projections import (
                                read_project_supplier_masters,
                            )

                            normalized = project_delta["normalized_presentation_leaf"]
                            vendor_ids = [normalized["vendor_id"]] if normalized.get("vendor_id") and normalized["include_in_dynamic"] == "yes" else []
                            async with repository._pool.connection() as supplier_conn:
                                async with supplier_conn.cursor() as supplier_cur:
                                    expected_masters = await _build_with_transaction_reader(supplier_cur, lambda fetchall, vendor_ids=vendor_ids:
                                        read_project_supplier_masters(fetchall, org_id="local", vendor_ids=vendor_ids))
                            assert project_delta["supplier_master_delta"] == {
                                "schema_version": "project_supplier_delta.v1", "checked_vendor_ids": vendor_ids,
                                "masters": expected_masters, "authority": project_delta["supplier_master_delta"]["authority"]}
                            from business_api.project_facts_publication import (
                                project_supplier_authority,
                            )

                            assert project_delta["supplier_master_delta"]["authority"] == project_supplier_authority(
                                expected_masters, native={"project_id": project, "project_ids": [project]})
                        else:
                            assert "supplier_master_delta" not in project_delta
                        if field == "remark":
                            assert leaf["remark"] == "Scalar note"
                            assert "financial" not in project_delta
                            assert project_delta["unchanged_financial_ref"] == {
                                "value_hash_schema": "project_values.v1",
                                "value_hash": canonical_content_hash(values_before[project]),
                                "revision": values_before[project]["financial_output_revision"],
                            }
                            assert project_delta["normalized_presentation_leaf"]["remark"] == "Scalar note"
                            from costflow.services.scalar_edit_delta import (
                                ScalarDeltaBaseMismatch,
                                require_scalar_leaf_base,
                                retain_financial_values,
                                verified_scalar_delta,
                            )

                            verified_scalar_delta(event.authoritative, event.content_hash,
                                                  client_mutation_id=body.client_mutation_id)
                            _admit(postgres_dsn, project)
                            materialized = await repository.run_queued_compute_jobs(max_jobs=1)
                            assert materialized.completed == 1 and not materialized.failed
                            latest_facts, _, _, _ = _read_clients(postgres_dsn, expected_cost=expected_cost)
                            # Another client already fetched the committed remark.
                            # Its financial body still matches this ACK, but applying
                            # the same leaf transition again must be rejected.
                            retained = retain_financial_values(latest_facts["scope"]["project_financial_rows"][0]["values"],
                                project_delta["unchanged_financial_ref"], org_id="local", project_id=project)
                            assert retained.values == values_before[project]
                            with pytest.raises(ScalarDeltaBaseMismatch):
                                require_scalar_leaf_base(latest_facts, project_delta)
                    if "financial" in project_delta:
                        patch = project_delta["financial"]
                        reconstructed = json.loads(json.dumps(values_before[project]))
                        assert canonical_content_hash(reconstructed) == patch["base_value_hash"]
                        for key in patch["deleted_value_keys"]:
                            del reconstructed[key]
                        reconstructed.update(patch["changed_values"])
                        removed = set(patch["deleted_cost_codes"]) | set(patch["cost_fact_positions"])
                        facts = [row for row in reconstructed["financial_by_cost_code"] if row["cost_code"] not in removed]
                        for row in sorted(patch["upserted_cost_facts"], key=lambda row: patch["cost_fact_positions"][row["cost_code"]]):
                            facts.insert(patch["cost_fact_positions"][row["cost_code"]], row)
                        reconstructed["financial_by_cost_code"] = facts
                        published = (await _rows(repository, "select values from business_project_financial_current_read where project_id=%s", (project,)))[0]["values"]
                        assert reconstructed == published
                        assert canonical_content_hash(reconstructed) == patch["target_value_hash"]
                        from costflow.services.scalar_edit_delta import (
                            apply_financial_values,
                            verified_scalar_delta,
                        )

                        verified_scalar_delta(event.authoritative, event.content_hash,
                                              client_mutation_id=body.client_mutation_id)
                        candidate = apply_financial_values(values_before[project], patch,
                                                           org_id="local", project_id=project)
                        assert candidate.values == published
                        assert candidate.target_value_hash == patch["target_value_hash"]
                        if field == "split_amount" and project == "project-1":
                            _admit(postgres_dsn, project)
                            materialized = await repository.run_queued_compute_jobs(max_jobs=1)
                            assert materialized.completed == 1 and not materialized.failed
                            facts, _, _, _ = _read_clients(postgres_dsn, expected_cost=expected_cost)
                            assert facts["schema_version"] == "project_facts.v3"
                            from costflow.services.project_bucket_hash import (
                                verify_project_bucket_manifest,
                            )

                            verify_project_bucket_manifest(facts)
                            assert facts["dictionary_refs"] == project_delta["dictionary_refs"]
                            assert facts["display_context_refs"] == project_delta["display_context_refs"]
                            assert "facts" not in facts["scope"]
                            assert "contract_displays" not in facts["scope"]
                            assert facts["scope"]["contract_display_schema"] == "project_contract_allocations.v1"
                            authority = project_delta["presentation_authority"]
                            assert facts["authority"]["cost_code"][authority["row_key"]] == authority["descriptor"]
                            from costflow.services.project_fact_views import (
                                normalize_project_flow_input,
                            )
                            from costflow.services.project_facts import (
                                project_facts_content_hash,
                                unpack_project_facts,
                            )

                            full_scope = unpack_project_facts(facts, expected_hash=project_facts_content_hash(facts),
                                                             expected_org_id="local", expected_project_id=project)
                            expected_leaf = next(row for row in full_scope["flows"] if row["row_id"] == body.entity_id)
                            normalized_leaf = normalize_project_flow_input(project_delta["presentation_leaf"],
                                entries=full_scope["entries"],
                                contract_entries={entry["id"]: entry for entry in expected_leaf["attributed_contract_entries"]},
                                ledger_annotations={("flow", body.entity_id): expected_leaf["ledger_comparison"]})
                            assert normalized_leaf == expected_leaf
                            assert project_delta["normalized_presentation_leaf"] == expected_leaf
                            baseline = facts["scope"]["project_financial_rows"][0]["values"]
                            assert canonical_content_hash(baseline) == patch["target_value_hash"]
                            from fastapi.testclient import TestClient

                            from business_api.app import create_app
                            from business_api.config import Settings

                            class Auth:
                                async def user_from_bearer(self, token):
                                    return UserContext(user_id="test", role="super_admin")

                            provider = PostgresReadModelProvider(postgres_dsn)
                            app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
                                supabase_url="http://kong:8000", supabase_anon_key="anon"),
                                auth_backend=Auth(), read_model_provider=provider)
                            try:
                                with TestClient(app) as client:
                                    for schema in ("project_facts.v2", "project_facts.v3"):
                                        response = client.get("/runtime/snapshots", params={"scope_key": project, "view_key": "project_facts"},
                                            headers={"Authorization": "Bearer valid", "X-CostFlow-Actor-Session-Id": "test",
                                                     "X-CostFlow-Client-Version": "2.3.4", "X-CostFlow-Presentation-Contract": "costflow.view_presentation.v4",
                                                     "X-CostFlow-Project-Facts": schema})
                                        assert response.status_code == 200, response.text
                                        packet = response.json()["payload"]
                                        assert packet["schema_version"] == schema
                                        assert ("facts" in packet["scope"]) == (schema == "project_facts.v2")
                                        if schema == "project_facts.v3":
                                            assert canonical_content_hash(packet["scope"]["project_financial_rows"][0]["values"]) == patch["target_value_hash"]
                            finally:
                                provider.close()
                if field == "split_amount":
                    from business_api.repository import MutationRejected, RevisionConflict

                    heads = await _rows(repository, "select project_id,financial_revision from business_project_financial_heads order by project_id")
                    stale = body.model_copy(update={"client_mutation_id": uuid.uuid4().hex, "expected_revision": 0})
                    with pytest.raises(RevisionConflict):
                        await repository.commit_mutation(stale, **{**kwargs, "operation_id": uuid.uuid4().hex})
                    denied = body.model_copy(update={"client_mutation_id": uuid.uuid4().hex, "expected_revision": result.revision})
                    with pytest.raises(MutationRejected) as rejection:
                        await repository.commit_mutation(denied, **{**kwargs, "operation_id": uuid.uuid4().hex,
                            "user": UserContext(user_id="foreign-reader", role="user", project_ids=["deferred-peer"])})
                    assert rejection.value.status_code == 403
                    assert await _rows(repository, "select project_id,financial_revision from business_project_financial_heads order by project_id") == heads
                    assert len(await _rows(repository, "select audit_id from business_mutations where entity_type='split_row'")) == 1
                    assert _status(postgres_dsn)["state"] == "ready"
            assert await _rows(repository, "select row_id,split_amount,xmin::text as physical "
                "from business_flow_projection_leaf_rows where row_id<>'published-1-0' order by row_id") == peers_before
            assert (await _rows(repository, "select amount from source_transactions where record_key='published-1'"))[0]["amount"] == "50"
            if field == "include_in_dynamic" and not outbox_failure:
                from costflow.services.project_facts import _unpack_project_scope
                from costflow.services.scalar_edit_delta import require_scalar_leaf_base

                _admit(postgres_dsn, "project-1")
                publication = await repository.run_queued_compute_jobs(max_jobs=1)
                assert publication.completed == 1 and not publication.failed
                inactive_facts, _, _, _ = _read_clients(postgres_dsn, expected_cost=95)
                assert inactive_facts["leaf_scope"] == "all_project_flows.v1"
                retained = next(row for row in inactive_facts["leaves"] if row["row_id"] == body.entity_id)
                assert retained["include_in_dynamic"] == "no"
                assert body.entity_id not in {row["row_id"] for row in _unpack_project_scope(inactive_facts, "project-1")["flows"]}
                restored = body.model_copy(update={"client_mutation_id": uuid.uuid4().hex,
                    "expected_revision": result.revision, "payload": {**body.payload, "new_value": "yes"}})
                restored_result = await repository.commit_mutation(restored,
                    **{**kwargs, "operation_id": restored.client_mutation_id})
                assert not restored_result.queued_jobs
                restored_delta = restored_result.authoritative["committed_delta"]["projects"]["project-1"]
                require_scalar_leaf_base(inactive_facts, restored_delta)
                assert restored_delta["normalized_presentation_leaf"]["include_in_dynamic"] == "yes"
                assert restored_delta["supplier_master_delta"]["checked_vendor_ids"] == [
                    restored_delta["normalized_presentation_leaf"]["vendor_id"]]
            if field == "recognized_project_name":
                second = body.model_copy(update={"entity_id": "published-1-1", "client_mutation_id": uuid.uuid4().hex})
                second_result = await repository.commit_mutation(second,
                    **{**kwargs, "operation_id": second.client_mutation_id})
                assert not second_result.queued_jobs
                count_changes = {project: delta["flow_identity_delta"]["record_count_delta"] for project, delta
                                 in second_result.authoritative["committed_delta"]["projects"].items()}
                assert count_changes == {"project-1": -1, "deferred-peer": 0}
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize(("field", "value"), [("split_amount", "25"), ("split_amount", "35.75"),
                                              ("recognized_cost_code", "01-01-0010")])
def test_scalar_edit_preparation_reads_authority_and_dedupes_unchanged_cost(postgres_dsn, monkeypatch, field, value):
    from business_api import deferred_project_publication
    from business_api.financial_edit import prepare_scalar_edit, publish_scalar_edit
    from business_api.financial_ledger_accounting import lock_accounting_mutation_scope
    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.models import MutationDryRunRequest
    from business_api.postgres_mutations import apply_split_row_mutation

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    changed_amount = field == "split_amount" and value == "35.75"
    status_reads = []
    read_status = deferred_project_publication.read_project_input_statuses

    def observed_status(*args, **kwargs):
        result = read_status(*args, **kwargs)
        status_reads.append(result)
        return result

    monkeypatch.setattr(deferred_project_publication, "read_project_input_statuses", observed_status)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                        before=FinancialLeafBaseline({}, 0))
                    await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
            heads = await _rows(repository, "select project_id,financial_revision from business_project_financial_heads order by project_id")
            operation = uuid.uuid4().hex
            user = UserContext(user_id="test", role="super_admin")
            body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="published-1-0",
                client_mutation_id=operation, expected_revision=1,
                payload={"project_id": "project-1", "field_key": field, "new_value": value})
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    prepared = await prepare_scalar_edit(cur, body, user, operation_id=operation)
                    assert status_reads[-1]["project-1"]["state"] == "ready"
                    assert set(status_reads[-1]["project-1"]["financial_values"]) == {"financial_output_revision"}
                    assert "financial_by_cost_code" in prepared.snapshot.financial_baseline["project-1"]["values"]
                    assert prepared.before["split_amount"] == 25
                    await lock_accounting_mutation_scope(cur, body, user)
                    await apply_split_row_mutation(cur, body, user)
                    manual = await (await cur.execute("select revision from split_rows where row_id='published-1-0'")).fetchone()
                    result = await publish_scalar_edit(cur, prepared, expected_manual_revision=manual["revision"])
                    assert result["flow_revision"] == 2
                    assert result["financial_values"]["project-1"]["summary_incurred_cost"] == (130.75 if changed_amount else 120)
            current = await _rows(repository, "select project_id,financial_revision from business_project_financial_heads order by project_id")
            if not changed_amount:
                assert current == heads and result["changed_project_ids"] == ()
            else:
                assert result["changed_project_ids"] == ("project-1",)
                assert current[0] == heads[0]  # Independent deferred-peer.
            published = (await _rows(repository, "select values from business_project_financial_current_read where project_id='project-1'"))[0]["values"]
            assert result["financial_values"]["project-1"] == published
            assert _status(postgres_dsn)["state"] == "ready"
            if changed_amount:
                from business_api.read_models import ReadModelUnavailable

                async with repository._pool.connection() as conn:
                    await conn.execute("update business_dependency_revisions set revision=revision+1 "
                                       "where org_id='local' and scope_key='project:project-1'")
                outputs = await _rows(repository, "select output_revision from business_project_rollup_outputs order by output_revision")
                with pytest.raises(ReadModelUnavailable, match="current sealed financial baseline"):
                    async with repository._pool.connection() as conn:
                        async with conn.cursor() as cur:
                            await prepare_scalar_edit(cur, body, user, operation_id=uuid.uuid4().hex)
                assert await _rows(repository, "select output_revision from business_project_rollup_outputs order by output_revision") == outputs
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("failure_stage", [None, "financial", "missing_baseline", "sibling_baseline"])
def test_scalar_patch_uses_atomic_financial_seals(postgres_dsn, monkeypatch, failure_stage):
    from decimal import Decimal

    from business_api.dependency_scopes import mutation_scope
    from business_api.financial_edit import (
        compute_financial_patch,
        derive_edit_impact,
        financial_patch_values,
        load_financial_inputs,
        read_financial_edit_leaf,
    )
    from business_api.financial_ledger_accounting import lock_accounting_mutation_scope
    from business_api.flow_financial_changes import (
        FinancialLeafBaseline,
        publish_financial_leaf_baseline,
        publish_resolved_financial_leaf_outputs,
    )
    from business_api.flow_projection_jobs import publish_scalar_flow_edit
    from business_api.models import MutationDryRunRequest
    from business_api.postgres_mutations import apply_split_row_mutation
    from business_api.project_analysis_outputs import (
        _publish_project_financial_inputs,
        prepare_financial_publication_from_values,
    )
    from business_api.project_publication_inputs import (
        capture_project_publication_snapshot,
        lock_project_publication_snapshot,
    )
    from business_api.project_rollup_jobs import PreparedProjectRollup

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    fail_after_publication = failure_stage is not None

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await publish_financial_leaf_baseline(cur, org_id="local", source_key="", source_records=None,
                        before=FinancialLeafBaseline({}, 0))
                    await publish_resolved_financial_leaf_outputs(cur, org_id="local", source_key="", source_records=None)
            fingerprints_before = await _rows(repository, "select *,xmin::text as physical from "
                "business_flow_leaf_financial_fingerprints order by row_id")
            flow_before = await _rows(repository, "select * from business_flow_projection_outputs order by output_revision")
            heads_before = await _rows(repository, "select project_id,financial_revision,xmin::text as physical "
                                       "from business_project_financial_heads order by project_id")
            output_before = await _rows(repository, "select * from business_project_rollup_outputs order by output_revision")
            job = {"job_id": uuid.uuid4().hex, "job_type": "recalculate_project_rollups",
                   "project_ids": ["project-1"], "request_scope": {
                       "scope_version": 2, "scope_kind": "records", "global_reason": None,
                       "source_records": [{"source_key": "ramp", "record_key": "published-1"}],
                       "write_project_ids": ["project-1"], "comparison_project_ids": ["project-1"]}}
            try:
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        user = UserContext(user_id="test", role="super_admin")
                        body = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id="published-1-0",
                            client_mutation_id=job["job_id"], expected_revision=1,
                            payload={"project_id": "project-1", "field_key": "split_amount", "new_value": "35.75"})
                        edit_scope = await mutation_scope(cur, (body,), user)
                        job["_edit_mutation_scope"] = edit_scope
                        versions_before = {row["scope_key"]: row["revision"] for row in await (await cur.execute(
                            "select scope_key,revision from business_dependency_revisions where org_id='local'")).fetchall()}
                        snapshot = await capture_project_publication_snapshot(cur, job, write=True)
                        guard = await lock_project_publication_snapshot(cur, job, snapshot)
                        assert set(edit_scope.keys) <= set(guard.scope.keys)
                        assert guard.scope.write_keys == edit_scope.write_keys
                        await lock_accounting_mutation_scope(cur, body, user)
                        versions_after = {row["scope_key"]: row["revision"] for row in await (await cur.execute(
                            "select scope_key,revision from business_dependency_revisions where org_id='local'")).fetchall()}
                        assert {key for key in versions_before.keys() | versions_after.keys()
                                if versions_before.get(key, 0) != versions_after.get(key, 0)} == set(edit_scope.write_keys)
                        assert all(versions_after[key] == versions_before.get(key, 0) + 1 for key in edit_scope.write_keys)
                        before = await read_financial_edit_leaf(cur, org_id="local", row_id="published-1-0")
                        impact = derive_edit_impact(before, {**before, "split_amount": Decimal("35.75")}, "split_amount")
                        captured = await load_financial_inputs(cur, impact, guard=guard)
                        await apply_split_row_mutation(cur, body, user)
                        manual = await (await cur.execute("select revision from split_rows where row_id='published-1-0'")).fetchone()
                        if failure_stage == "missing_baseline":
                            await cur.execute("delete from business_flow_leaf_financial_fingerprints where row_id='published-1-0'")
                        elif failure_stage == "sibling_baseline":
                            await cur.execute("update business_flow_leaf_financial_fingerprints set financial_hash=%s "
                                              "where row_id='published-1-1'", ("a" * 64,))
                        after, flow = await publish_scalar_flow_edit(cur, before=before, field="split_amount",
                            expected_manual_revision=manual["revision"], guard=guard)
                        assert flow.output_revision == 2 and flow.leaf_rows == 1
                        patch = compute_financial_patch(captured, derive_edit_impact(before, after, "split_amount"))
                        previous = {project: entry["values"] for project, entry in snapshot.financial_baseline.items()}
                        values = financial_patch_values(previous, patch, source_tokens_by_project={
                            project: value["summary_source_project_tokens"] for project, value in previous.items()})
                        prepared = PreparedProjectRollup(patch.changed_project_ids, values)
                        from business_api.read_models import ReadModelUnavailable
                        with pytest.raises(ReadModelUnavailable, match="protected publication scope"):
                            await prepare_financial_publication_from_values(cur, snapshot,
                                PreparedProjectRollup(("deferred-peer",), {"deferred-peer": {}}))
                        with pytest.raises(ReadModelUnavailable, match="protected publication scope"):
                            await prepare_financial_publication_from_values(cur, snapshot, PreparedProjectRollup((), {}))
                        plan = await prepare_financial_publication_from_values(cur, snapshot, prepared)
                        result = await _publish_project_financial_inputs(cur, job, guard, plan)
                        assert result.output_revision == output_before[-1]["output_revision"] + 1
                        if failure_stage == "financial":
                            raise RuntimeError("injected after financial publication")
            except RuntimeError as exc:
                assert failure_stage == "financial" and str(exc) == "injected after financial publication"
            except ValueError as exc:
                assert str(exc) == {
                    "missing_baseline": "scalar FLOW publication requires complete financial leaf baselines",
                    "sibling_baseline": "scalar FLOW publication found a changed sibling baseline",
                }[failure_stage]
            heads_after = await _rows(repository, "select project_id,financial_revision,xmin::text as physical "
                                      "from business_project_financial_heads order by project_id")
            assert [head for head in heads_after if head["project_id"] == "deferred-peer"] == [
                head for head in heads_before if head["project_id"] == "deferred-peer"]
            leaf = (await _rows(repository, "select split_amount,output_revision from business_flow_projection_leaf_rows "
                               "where row_id='published-1-0'"))[0]
            if fail_after_publication:
                assert heads_after == heads_before
                assert await _rows(repository, "select * from business_project_rollup_outputs order by output_revision") == output_before
                assert leaf == {"split_amount": Decimal(25), "output_revision": 1}
                assert await _rows(repository, "select row_id from split_rows where row_id='published-1-0'") == []
                assert await _rows(repository, "select * from business_flow_projection_outputs order by output_revision") == flow_before
            else:
                assert leaf == {"split_amount": Decimal("35.75"), "output_revision": 2}
                current = (await _rows(repository, "select values,input_proof,input_hash from business_project_financial_snapshot_read "
                    "where project_id='project-1' and output_revision=(select max(output_revision) from business_project_rollup_outputs)"))[0]
                assert current["values"]["summary_incurred_cost"] == 130.75
                assert current["values"]["summary_paid_amount"] == 95.75
                assert current["input_proof"]["schema_version"] == 2
                from business_api.change_events import canonical_content_hash
                assert canonical_content_hash(current["input_proof"]) == current["input_hash"]
                assert _status(postgres_dsn)["state"] == "ready"
                assert (await _rows(repository, "select revision from business_projection_revisions where projection_key='flow'"))[0]["revision"] == 2
                assert (await _rows(repository, "select leaf_rows from business_flow_projection_outputs where output_revision=2"))[0]["leaf_rows"] == 1
            fingerprints_after = await _rows(repository, "select *,xmin::text as physical from "
                "business_flow_leaf_financial_fingerprints order by row_id")
            for old, current in zip(fingerprints_before, fingerprints_after, strict=True):
                if fail_after_publication or old["row_id"] != "published-1-0":
                    assert old == current
                else:
                    assert old["financial_hash"] != current["financial_hash"]
                    assert old["output_hash"] != current["output_hash"]
            assert (await _rows(repository, "select amount from source_transactions where record_key='published-1'"))[0]["amount"] == "50"
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_many_project_seal_reuses_validated_inputs_and_batches_atomic_writes(postgres_dsn, monkeypatch):
    import json

    from psycopg import AsyncCursor

    import business_api.project_analysis_outputs as outputs
    import business_api.project_facts_publication as limits
    import business_api.project_publication_inputs as inputs
    from business_api.change_events import canonical_content_hash

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    scope_reads, baseline_reads, batches, validations = [], [], [], []
    baseline_results = []
    proof_encodings, base_encodings = [], []
    original_inputs = inputs._scope_inputs
    original_baseline = inputs._financial_baseline
    original_execute, original_dumps = AsyncCursor.execute, json.dumps
    fail_second_batch = [False]
    measure_encodings = [True]
    original_limit = limits.MAX_PREPARED_BYTES
    original_prepare = outputs._prepare_financial_publication

    async def bounded_prepare(cur, job, snapshot):
        monkeypatch.setattr(limits, "MAX_PREPARED_BYTES", original_limit)
        plan = await original_prepare(cur, job, snapshot)
        # One complete coverage vector per project would exceed this allowance.
        allowance = 2 * 1024 * 1024
        assert outputs._serialized_preparation_bytes(plan.source_coverage) * len(plan.publication) > allowance
        monkeypatch.setattr(limits, "MAX_PREPARED_BYTES", plan.retained_bytes + allowance)
        return plan

    monkeypatch.setattr(outputs, "_prepare_financial_publication", bounded_prepare)

    async def observed_inputs(*args, **kwargs):
        scope_reads.append(1)
        return await original_inputs(*args, **kwargs)

    async def observed_baseline(*args, **kwargs):
        result = await original_baseline(*args, **kwargs)
        baseline_results.append(result)
        return result

    async def observed_execute(cur, query, *args, **kwargs):
        if "select project_id,values,input_hash from business_project_financial_snapshot_read" in str(query):
            # The second invocation is a version-only probe: the guarded
            # lateral read is skipped for the already verified immutable F.
            baseline_reads.append(args[0][-1])
        if "select txid_current() as transaction_id,not exists(" in str(query):
            validations.append(1)
        if "insert into business_project_financial_publications" in str(query) and "values(" in str(query):
            params = args[0]
            assert len(params) % 6 == 0
            batches.append(len(params) // 6)
            if fail_second_batch[0] and len(batches) == 2:
                raise RuntimeError("test second financial batch write failure")
        return await original_execute(cur, query, *args, **kwargs)

    def observed_dumps(value, *args, **kwargs):
        if isinstance(value, dict) and {"values", "snapshot", "publication"} <= value.keys():
            assert value["source_coverage"]["complete"] is True
            assert value["source_coverage"]["project_ids"] == sorted(value["publication"])
            assert all("source_coverage" not in entry for entry in value["publication"].values())
        if (measure_encodings[0] and isinstance(value, dict) and value.get("schema_version") in (1, 2)
                and "inputs" in value and "project_id" in value):
            (proof_encodings if "publication" in value else base_encodings).append(value["project_id"])
        return original_dumps(value, *args, **kwargs)

    monkeypatch.setattr(inputs, "_scope_inputs", observed_inputs)
    monkeypatch.setattr(inputs, "_financial_baseline", observed_baseline)
    monkeypatch.setattr(AsyncCursor, "execute", observed_execute)
    monkeypatch.setattr(json, "dumps", observed_dumps)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                    "select 'local','batch-' || number,'Project ' || number from generate_series(1,437) number")
                await _show_fixture_projects_in_cost_summary(conn)
                await conn.execute("insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,"
                    "entity_key,operation,entity_type,base_revision,revision) "
                    "select 'terminal-'||n,'terminal-'||n,'terminal-'||n,'test-user','terminal-'||n,"
                    "'upsert','project_profile',0,1 from generate_series(1,2219) n")
                await conn.execute("insert into business_compute_jobs(job_id,audit_id,operation_id,diagnostics_id,"
                    "job_type,project_ids,status) select 'terminal-'||n,'terminal-'||n,'terminal-'||n,'terminal-'||n,"
                    "'recalculate_project_rollups','[]'::jsonb,'dead' from generate_series(1,2219) n")
                await _queue_job(conn, uuid.uuid4().hex, [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            run = await repository.run_queued_compute_jobs(max_jobs=1)
            measure_encodings[0] = False
            assert run.completed == 1 and run.failed == 0, run.model_dump()
            output = (await _rows(repository, "select output_revision,row_count,content_hash from "
                                            "business_project_rollup_outputs order by output_revision desc limit 1"))[0]
            rows = await _rows(repository, "select project_id,values,input_proof,input_hash from "
                "business_project_financial_snapshot_read where output_revision=%s order by project_id",
                (output["output_revision"],))
            assert len(rows) == output["row_count"] == 438
            projects = sorted(row["project_id"] for row in rows)
            for row in rows:
                coverage = row["input_proof"]["publication"]["source_coverage"]
                assert coverage["complete"] is True and coverage["project_ids"] == projects
            refs = {row["input_proof"]["publication"]["terminal_coverage_hash"] for row in rows}
            assert len(refs) == 1
            shared = await _rows(repository, "select job_ids,octet_length(job_ids::text) as bytes from "
                "business_project_terminal_coverage where content_hash=any(%s::text[])", (list(refs),))
            assert len(shared) == 1 and len(shared[0]["job_ids"]) == 2219
            old_bytes = shared[0]["bytes"] * len(rows)
            new_bytes = shared[0]["bytes"] + sum(len(json.dumps(row["input_proof"]["publication"]["terminal_coverage_hash"])) for row in rows)
            assert new_bytes <= old_bytes * 0.05
            refs = await _rows(repository, "select publication.project_id,publication.financial_revision,"
                "version.content_hash as financial_hash,publication.presentation_hash "
                "from business_project_financial_publications publication join business_project_financial_versions version "
                "using(org_id,project_id,financial_revision) where output_revision=%s order by publication.project_id",
                (output["output_revision"],))
            assert canonical_content_hash({"schema": "project_refs.v1", "projects": refs}) == output["content_hash"]
            assert all(canonical_content_hash(row["input_proof"]) == row["input_hash"] for row in rows)
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
            assert len(scope_reads) == 2, "reuse RR project closures after the required final scope recheck"
            assert baseline_reads == [-1, baseline_results[0][0]]
            assert baseline_results[1][0] == baseline_results[0][0]
            assert baseline_results[1][1] is baseline_results[0][1], "same immutable F must reuse its verified financial baseline"
            assert batches == [100, 100, 100, 100, 38]
            assert len(validations) == 4, "retain entry, publisher, post-publish and worker full-vector checks"
            assert not base_encodings, "the incomplete proof hash is immediately invalidated by publication metadata"
            assert set(proof_encodings) == {row["project_id"] for row in rows}
            assert len(proof_encodings) <= 3 * len(rows), "capacity and final SHA must share one encoding"

            previous = await _rows(repository, "select scope_key,revision from business_dependency_revisions order by scope_key")
            async with repository._pool.connection() as conn:
                await _queue_job(conn, uuid.uuid4().hex, [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            batches.clear()
            fail_second_batch[0] = True
            failed = await repository.run_queued_compute_jobs(max_jobs=1)
            assert failed.failed == 1 and failed.completed == 0, failed.model_dump()
            assert batches == [100, 100]
            assert await _rows(repository, "select scope_key,revision from business_dependency_revisions order by scope_key") == previous
            assert await _rows(repository, "select project_id,values,input_proof,input_hash from "
                "business_project_financial_snapshot_read order by project_id") == rows
            assert await _rows(repository, "select output_revision,row_count,content_hash from business_project_rollup_outputs") == [output]
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("fault", ["before-publisher", "after-publisher", "after-handler", "proof-tamper"])
def test_financial_publish_retains_independent_proof_and_post_write_fences(postgres_dsn, monkeypatch, fault):
    import business_api.project_analysis_outputs as outputs
    import business_api.project_rollup_jobs as rollups

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    injected = []
    original_publish = rollups.publish_prepared_project_rollup
    original_handler = outputs._publish_project_financial_inputs

    async def change_vector(cur, job):
        # An accidental nested writer in this same transaction must invalidate
        # the publication even though all other sessions remain locked out.
        key = job["_dependency_guard"].versions[-1][0]
        await cur.execute("insert into business_dependency_revisions(org_id,scope_key,revision) "
            "values('local',%s,1) on conflict(org_id,scope_key) do update "
            "set revision=business_dependency_revisions.revision+1", (key,))
        injected.append(key)

    async def wrapped_publish(cur, job, prepared, **kwargs):
        if fault == "before-publisher":
            await change_vector(cur, job)
        elif fault == "proof-tamper":
            proof = next(iter(kwargs["input_proofs_by_project"].values()))["proof"]
            proof["publication"]["terminal_coverage_hash"] = "0" * 64
            injected.append("proof")
        result = await original_publish(cur, job, prepared, **kwargs)
        if fault == "after-publisher":
            await change_vector(cur, job)
        return result

    async def wrapped_handler(cur, job, guard, plan):
        result = await original_handler(cur, job, guard, plan)
        if fault == "after-handler":
            await change_vector(cur, job)
        return result

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            previous_rows = await _rows(repository, "select to_jsonb(row) value from business_project_financial_snapshot_read row "
                                                   "order by output_revision,project_id")
            previous_outputs = await _rows(repository, "select to_jsonb(row) value from business_project_rollup_outputs row "
                                                      "order by output_revision")
            previous_versions = await _rows(repository, "select scope_key,revision from business_dependency_revisions order by scope_key")
            monkeypatch.setattr(rollups, "publish_prepared_project_rollup", wrapped_publish)
            monkeypatch.setattr(outputs, "_publish_project_financial_inputs", wrapped_handler)
            job_id = uuid.uuid4().hex
            async with repository._pool.connection() as conn:
                await _queue_job(conn, job_id, [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            result = await repository.run_queued_compute_jobs(max_jobs=1)
            assert result.failed == 1 and result.completed == 0, result.model_dump()
            assert len(injected) == 1
            error = str((await _rows(repository, "select last_error from business_compute_jobs where job_id=%s", (job_id,)))[0])
            assert ("invalid identity" if fault == "proof-tamper" else "Inputs changed") in error
            assert await _rows(repository, "select to_jsonb(row) value from business_project_financial_snapshot_read row "
                                          "order by output_revision,project_id") == previous_rows
            assert await _rows(repository, "select to_jsonb(row) value from business_project_rollup_outputs row "
                                          "order by output_revision") == previous_outputs
            assert await _rows(repository, "select scope_key,revision from business_dependency_revisions order by scope_key") == previous_versions
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_financial_capacity_includes_retained_plan_and_final_proofs(postgres_dsn, monkeypatch):
    import business_api.project_analysis_outputs as outputs
    import business_api.project_facts_publication as publication

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    original = outputs._prepare_financial_publication
    limited_job = [None]
    checked = []

    async def measured(cur, job, snapshot):
        plan = await original(cur, job, snapshot)
        if job["job_id"] == limited_job[0]:
            assert plan.retained_bytes > 0
            monkeypatch.setattr(publication, "MAX_PREPARED_BYTES", plan.retained_bytes + 1)
            checked.append(plan.retained_bytes)
        return plan

    monkeypatch.setattr(outputs, "_prepare_financial_publication", measured)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            previous = await _rows(repository, "select to_jsonb(row) value from business_project_financial_snapshot_read row "
                                               "order by output_revision,project_id")
            versions = await _rows(repository, "select scope_key,revision from business_dependency_revisions order by scope_key")
            limited_job[0] = uuid.uuid4().hex
            async with repository._pool.connection() as conn:
                await _queue_job(conn, limited_job[0], [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            result = await repository.run_queued_compute_jobs(max_jobs=1)
            assert result.failed == 1 and result.completed == 0, result.model_dump()
            assert checked
            assert "bounded publication capacity" in str((await _rows(repository,
                "select last_error from business_compute_jobs where job_id=%s", (limited_job[0],)))[0])
            assert await _rows(repository, "select to_jsonb(row) value from business_project_financial_snapshot_read row "
                                          "order by output_revision,project_id") == previous
            assert await _rows(repository, "select scope_key,revision from business_dependency_revisions order by scope_key") == versions
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_project_capacity_counts_compressible_raw_facts_before_persisting(postgres_dsn, monkeypatch):
    import json

    import business_api.project_facts_publication as publication

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("update cloud_project_master set revision=revision+1, "
                                   "raw_json=jsonb_build_object('fixture_note',repeat('x',200000)) "
                                   "where project_id='project-1'")
                await _queue_job(conn, uuid.uuid4().hex, [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            assert (await repository.run_queued_compute_jobs(max_jobs=1)).completed == 1
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            assert (await repository.run_queued_compute_jobs(max_jobs=1)).completed == 1
            facts = (await asyncio.to_thread(_read_clients, postgres_dsn))[0]
            raw_bytes = len(json.dumps(facts, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
            previous = await _rows(repository, "select revision,manifest from business_project_analysis_heads")
            gzip_bytes = (await _rows(repository, "select octet_length(payload_gzip) size from business_project_runtime_snapshots"))[0]["size"]
            assert raw_bytes > 200000 and gzip_bytes < raw_bytes // 10
            async with repository._pool.connection() as conn:
                await _queue_job(conn, uuid.uuid4().hex, ["project-1"], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            assert (await repository.run_queued_compute_jobs(max_jobs=1)).completed == 1
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            monkeypatch.setattr(publication, "MAX_PREPARED_BYTES", raw_bytes // 2)
            result = await repository.run_queued_compute_jobs(max_jobs=1)
            assert result.failed == 1 and result.completed == 0, result.model_dump()
            assert await _rows(repository, "select revision,manifest from business_project_analysis_heads") == previous
            errors = await _rows(repository, "select last_error from business_compute_jobs where job_type=%s and status='failed'",
                                 (MATERIALIZE_PROJECT_FACTS_JOB,))
            assert len(errors) == 1 and "bounded publication capacity" in str(errors[0])
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_financial_seal_precedes_demand_and_unrelated_project_keeps_packet(postgres_dsn, monkeypatch):
    """A complete two-project F requires zero packets; opening P builds only P."""
    import business_api.project_facts_publication as publication

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    prepared = []
    original = publication.prepare_project_facts

    async def observed(*args, **kwargs):
        prepared.append(kwargs["project_id"])
        return await original(*args, **kwargs)

    monkeypatch.setattr(publication, "prepare_project_facts", observed)

    def generations():
        provider = PostgresReadModelProvider(postgres_dsn)
        try:
            return {scope: provider.require_runtime_project_inputs({"scope_key": scope, "project_ids": ()})
                    for scope in ("project-1", "__org__")}
        finally:
            provider.close()

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            assert prepared == []
            before = await asyncio.to_thread(_status, postgres_dsn)
            peer = await asyncio.to_thread(_status, postgres_dsn, "deferred-peer")
            before_generations = await asyncio.to_thread(generations)
            assert before["state"] == peer["state"] == "ready"
            assert before["financial_revision"] == peer["financial_revision"]
            target = target_for_status(org_id="local", project_id="project-1", status=before)
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            run = await repository.run_queued_compute_jobs(max_jobs=2)
            assert len(run.items) == 1 and run.items[0].job_type == MATERIALIZE_PROJECT_FACTS_JOB
            assert run.items[0].status == "succeeded", run.model_dump()
            assert prepared == ["project-1"]
            original_readback = await asyncio.to_thread(_read_clients, postgres_dsn)
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == [{"project_id": "project-1"}]
            assert await asyncio.to_thread(_admit, postgres_dsn) == "ready"

            changed = await _commit(repository, UserContext(user_id="peer-editor", role="super_admin"),
                "project_profile", "deferred-peer", payload={"field_key": "main_living_area", "new_value": 100})
            assert changed.queued_jobs
            run = await repository.run_queued_compute_jobs(max_jobs=10)
            assert run.items and all(item.status == "succeeded" for item in run.items), run.model_dump()
            after = await asyncio.to_thread(_status, postgres_dsn)
            assert after["state"] == "ready" and after["financial_revision"] > before["financial_revision"]
            assert after["input_proof"] == before["input_proof"]
            assert after["financial_values"] == before["financial_values"]
            assert target_for_status(org_id="local", project_id="project-1", status=after) == target
            assert await asyncio.to_thread(_admit, postgres_dsn) == "ready"
            assert await asyncio.to_thread(_read_clients, postgres_dsn) == original_readback
            assert prepared == ["project-1"]
            after_generations = await asyncio.to_thread(generations)
            assert after_generations["project-1"] == before_generations["project-1"]
            old_org = {item[0]: item for item in before_generations["__org__"]}
            new_org = {item[0]: item for item in after_generations["__org__"]}
            assert {project for project in old_org if old_org[project] != new_org[project]} == {"deferred-peer"}
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("publication_kind", ["global-financial", "project-facts"])
def test_unlocked_preparation_allows_code_ack_and_refunds_stale_publication(postgres_dsn, monkeypatch, publication_kind):
    """A real edit commits while expensive RR work is paused, before any gate."""
    import business_api.project_analysis_outputs as publication
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, SourceImportRequest

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        entered, release = asyncio.Event(), asyncio.Event()
        worker = None
        user = UserContext(user_id="concurrent-code-editor", role="super_admin")
        impact = ImpactGraph()
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_cost_code_dict(org_id,code,description,level) "
                                   "values('local','01-01-0020','Second code',3)")
            record = "speed_lark:request:two-phase-edit"
            request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=[{
                    "record_key": record, "request_no": "202609090099", "amount": "100", "flow_split_amount": "100",
                    "payee": "Recipient A", "status": "Approved", "flow_type": "Speed Lark",
                    "desc_project": "Published project", "sw_project_addr": "Published project",
                    "desc_cost_code": "01-01-0010", "sw_cost_code": "01-01-0010"}])
            await repository.import_source(request, user=user, impact=impact.resolve("import", "source_rows"),
                operation_id=request.client_import_id, diagnostics_id="two-phase-edit-source")
            seeded = await repository.run_queued_compute_jobs(max_jobs=10)
            assert seeded.completed == 5 and seeded.failed == 0, seeded.model_dump()
            outputs = await _rows(repository, "select to_jsonb(output) value from business_project_rollup_outputs output "
                                             "order by output_revision")
            snapshots = await _rows(repository, "select to_jsonb(snapshot) value from business_project_financial_snapshot_read "
                                               "snapshot order by output_revision,project_id")
            source = await _rows(repository, "select to_jsonb(source) value from source_transactions source "
                                            "where record_key=%s", (record,))
            if publication_kind == "project-facts":
                assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
                job_id = (await _rows(repository, "select job_id from business_compute_jobs where job_type=%s",
                                     (MATERIALIZE_PROJECT_FACTS_JOB,)))[0]["job_id"]
            else:
                job_id = uuid.uuid4().hex
                async with repository._pool.connection() as conn:
                    await _queue_job(conn, job_id, [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})

            original = publication.prepare_deferred_publication

            async def paused(cur, job):
                plan = await original(cur, job)
                if job["job_id"] == job_id:
                    await cur.execute("select current_setting('transaction_isolation') isolation,"
                                      "current_setting('transaction_read_only') read_only")
                    assert await cur.fetchone() == {"isolation": "repeatable read", "read_only": "on"}
                    assert "_dependency_guard" not in job
                    entered.set()
                    await asyncio.wait_for(release.wait(), 10)
                return plan

            monkeypatch.setattr(publication, "prepare_deferred_publication", paused)
            worker = asyncio.create_task(repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(job_id,)))
            await asyncio.wait_for(entered.wait(), 10)
            leaf = (await _rows(repository, "select row_id,output_revision from business_flow_projection_leaf_rows "
                                            "where record_key=%s and is_leaf", (record,)))[0]
            command = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=leaf["row_id"],
                field_key="recognized_cost_code", expected_revision=leaf["output_revision"], revision_scope="row",
                client_mutation_id=uuid.uuid4().hex,
                payload={"row_id": leaf["row_id"], "field_key": "recognized_cost_code", "new_value": "01-01-0020"})
            # The old implementation cannot finish this ACK until release is
            # set: it holds G for F, or the same project's read guard for M.
            changed = await asyncio.wait_for(repository.commit_mutation(command, user=user,
                impact=impact.resolve("update", "split_row"), operation_id=command.client_mutation_id,
                diagnostics_id="two-phase-code-ack"), 2)
            assert changed.queued_jobs and not worker.done()
            assert await _rows(repository, "select recognized_cost_code from split_rows where row_id=%s",
                               (leaf["row_id"],)) == [{"recognized_cost_code": "01-01-0020"}]
            versions = await _rows(repository, "select scope_key,revision from business_dependency_revisions order by scope_key")
            release.set()
            result = await asyncio.wait_for(worker, 10)
            assert result.attempted == result.failed == result.completed == 0 and not result.items, result.model_dump()
            assert await _rows(repository, "select status,attempts,lease_token,last_error from business_compute_jobs "
                                           "where job_id=%s", (job_id,)) == [
                {"status": "queued", "attempts": 0, "lease_token": None, "last_error": None}]
            assert await _rows(repository, "select scope_key,revision from business_dependency_revisions order by scope_key") == versions
            assert await _rows(repository, "select to_jsonb(output) value from business_project_rollup_outputs output "
                                          "order by output_revision") == outputs
            assert await _rows(repository, "select to_jsonb(snapshot) value from business_project_financial_snapshot_read "
                                          "snapshot order by output_revision,project_id") == snapshots
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
            assert await _rows(repository, "select project_id from business_project_runtime_snapshots") == []
            assert await _rows(repository, "select to_jsonb(source) value from source_transactions source "
                                          "where record_key=%s", (record,)) == source
            completed = await repository.run_queued_compute_jobs(max_jobs=20)
            assert completed.items and completed.failed == 0, completed.model_dump()
            if publication_kind == "project-facts":
                old = (await _rows(repository, "select output_detail from business_compute_jobs where job_id=%s", (job_id,)))[0]
                assert old["output_detail"]["superseded"] is True
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            assert (await repository.run_queued_compute_jobs(max_jobs=1)).completed == 1
            facts, _digest, _revision, _views = await asyncio.to_thread(
                _read_clients, postgres_dsn, expected_cost=220, expected_leaves=5)
            current = next(row for row in facts["leaves"] if row["row_id"] == leaf["row_id"])
            assert current["recognized_cost_code"] == "01-01-0020"
        finally:
            release.set()
            if worker is not None and not worker.done():
                await asyncio.wait_for(worker, 10)
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("publication_kind", ["scoped-financial", "project-facts"])
def test_prepared_project_merges_disjoint_financial_commit(postgres_dsn, monkeypatch, publication_kind):
    import business_api.project_analysis_outputs as publication

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        entered, release = asyncio.Event(), asyncio.Event()
        worker = None
        try:
            await _initial_financial(repository)
            before = await asyncio.to_thread(_status, postgres_dsn)
            if publication_kind == "project-facts":
                assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
                job_id = (await _rows(repository, "select job_id from business_compute_jobs where job_type=%s",
                                     (MATERIALIZE_PROJECT_FACTS_JOB,)))[0]["job_id"]
            else:
                job_id = uuid.uuid4().hex
                async with repository._pool.connection() as conn:
                    await _queue_job(conn, job_id, ["project-1"], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            prepare = publication.prepare_deferred_publication

            async def paused(cur, job):
                result = await prepare(cur, job)
                if job["job_id"] == job_id:
                    assert not result.snapshot.scope.global_write
                    entered.set()
                    await asyncio.wait_for(release.wait(), 10)
                return result

            monkeypatch.setattr(publication, "prepare_deferred_publication", paused)
            worker = asyncio.create_task(repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(job_id,)))
            await asyncio.wait_for(entered.wait(), 10)
            changed = await _commit(repository, UserContext(user_id="peer-editor", role="super_admin"),
                "project_profile", "deferred-peer", payload={"field_key": "main_living_area", "new_value": 100})
            peer_result = await repository.run_queued_compute_jobs(max_jobs=10,
                target_job_ids=tuple(job.job_id for job in changed.queued_jobs))
            assert peer_result.completed == len(changed.queued_jobs) and peer_result.failed == 0, peer_result.model_dump()
            peer = await asyncio.to_thread(_status, postgres_dsn, "deferred-peer")
            assert peer["state"] == "ready" and peer["financial_revision"] > before["financial_revision"]
            release.set()
            result = await asyncio.wait_for(worker, 10)
            assert result.completed == 1 and result.failed == 0, result.model_dump()
            after_peer = await asyncio.to_thread(_status, postgres_dsn, "deferred-peer")
            assert after_peer["state"] == "ready"
            assert after_peer["financial_values"] == peer["financial_values"]
            assert after_peer["input_proof"] == peer["input_proof"]
            if publication_kind == "project-facts":
                packet = await asyncio.to_thread(_read_clients, postgres_dsn)
                assert int(packet[2]) == before["financial_revision"] < peer["financial_revision"]
                assert await asyncio.to_thread(_admit, postgres_dsn) == "ready"
            else:
                assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
                after = await asyncio.to_thread(_status, postgres_dsn)
                assert after["state"] == "ready" and after["financial_values"] == before["financial_values"]
        finally:
            release.set()
            if worker is not None and not worker.done():
                await asyncio.wait_for(worker, 10)
            await repository._pool.close()

    _run_async(scenario())


def test_scoped_preparation_defers_when_legacy_commit_requires_global_repair(postgres_dsn, monkeypatch):
    import business_api.project_analysis_outputs as publication

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        entered, release = asyncio.Event(), asyncio.Event()
        worker = None
        try:
            await _initial_financial(repository)
            job_id = uuid.uuid4().hex
            async with repository._pool.connection() as conn:
                await _queue_job(conn, job_id, ["project-1"], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            prepare = publication.prepare_deferred_publication
            captured = []

            async def paused(cur, job):
                result = await prepare(cur, job)
                if job["job_id"] == job_id:
                    captured.append(result.snapshot.scope.global_write)
                    if len(captured) == 1:
                        entered.set()
                        await asyncio.wait_for(release.wait(), 10)
                return result

            monkeypatch.setattr(publication, "prepare_deferred_publication", paused)
            worker = asyncio.create_task(repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(job_id,)))
            await asyncio.wait_for(entered.wait(), 10)
            legacy_id = uuid.uuid4().hex
            async with repository._pool.connection() as conn:
                await _queue_job(conn, legacy_id, ["deferred-peer"], request_scope={})
            legacy = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(legacy_id,))
            assert legacy.completed == 1 and legacy.failed == 0, legacy.model_dump()
            before = await _rows(repository, "select output_revision from business_project_rollup_outputs order by output_revision")
            release.set()
            result = await asyncio.wait_for(worker, 10)
            assert result.attempted == 0 and not result.items, result.model_dump()
            assert await _rows(repository, "select output_revision from business_project_rollup_outputs order by output_revision") == before
            assert await _rows(repository, "select status,attempts from business_compute_jobs where job_id=%s", (job_id,)) == [
                {"status": "queued", "attempts": 0}]
            repair = await repository.run_queued_compute_jobs(max_jobs=1, target_job_ids=(job_id,))
            assert repair.completed == 1 and repair.failed == 0, repair.model_dump()
            assert captured == [False, True], "A new global requirement restarts RR; it must not upgrade the held P guard"
            for project in ("project-1", "deferred-peer"):
                assert (await asyncio.to_thread(_status, postgres_dsn, project))["state"] == "ready"
        finally:
            release.set()
            if worker is not None and not worker.done():
                await asyncio.wait_for(worker, 10)
            await repository._pool.close()

    _run_async(scenario())


def test_source_refresh_supersedes_old_target_and_publishes_only_current_amount(postgres_dsn, monkeypatch):
    from business_api.impact import ImpactGraph
    from business_api.models import SourceImportRequest

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            old = await asyncio.to_thread(_status, postgres_dsn)
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            queued = await _rows(repository, "select job_id from business_compute_jobs where job_type=%s",
                                 (MATERIALIZE_PROJECT_FACTS_JOB,))
            request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=[{
                    "record_key": "speed_lark:request:deferred-source", "request_no": "202609090001",
                    "amount": "200", "flow_split_amount": "200", "payee": "Recipient A", "status": "Approved",
                    "flow_type": "Speed Lark", "desc_project": "Published project", "desc_cost_code": "01-01-0010",
                    "sw_project_addr": "Published project", "sw_cost_code": "01-01-0010"}])
            imported = await repository.import_source(request, user=UserContext(user_id="source-editor", role="super_admin"),
                impact=ImpactGraph().resolve("import", "source_rows"), operation_id=request.client_import_id,
                diagnostics_id="deferred-source-refresh")
            assert imported.queued_jobs
            assert (await asyncio.to_thread(_status, postgres_dsn))["state"] == "pending"
            assert all(job.request_scope["scope_version"] == 2 for job in imported.queued_jobs)
            assert (await asyncio.to_thread(_status, postgres_dsn, "deferred-peer"))["state"] == "ready"
            run = await repository.run_queued_compute_jobs(max_jobs=20)
            assert run.items and all(item.status == "succeeded" for item in run.items), run.model_dump()
            output = await _rows(repository, "select output_detail from business_compute_jobs where job_id=%s",
                                 (queued[0]["job_id"],))
            assert output[0]["output_detail"]["superseded"] is True
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
            current = await asyncio.to_thread(_status, postgres_dsn)
            assert current["state"] == "ready" and current["input_hash"] != old["input_hash"]
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            run = await repository.run_queued_compute_jobs(max_jobs=2)
            assert len(run.items) == 1 and run.items[0].status == "succeeded", run.model_dump()
            await asyncio.to_thread(_read_clients, postgres_dsn, expected_cost=320, expected_leaves=5)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_unassigned_record_financial_tail_preserves_unrelated_ready_packet(postgres_dsn, monkeypatch):
    from business_api.impact import ImpactGraph
    from business_api.models import MutationDryRunRequest, SourceImportRequest

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="unassigned-editor", role="super_admin")
        impact = ImpactGraph()
        try:
            await _initial_financial(repository)
            record = "speed_lark:request:unassigned-publication"
            request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=[{
                    "record_key": record, "request_no": "202609090003", "amount": "10", "flow_split_amount": "10",
                    "payee": "Recipient A", "status": "Approved", "flow_type": "Speed Lark",
                    "desc_project": "Unassigned address", "sw_project_addr": "Unassigned address",
                    "desc_cost_code": "01-01-9999", "sw_cost_code": "01-01-9999"}, {
                    # The first genuine import also establishes the existing
                    # supplier output later copied by the unassigned record.
                    "record_key": "speed_lark:request:known-publication", "request_no": "202609090004",
                    "amount": "10", "flow_split_amount": "10", "payee": "Recipient A", "status": "Approved",
                    "flow_type": "Speed Lark", "desc_project": "Published project", "sw_project_addr": "Published project",
                    "desc_cost_code": "01-01-0010", "sw_cost_code": "01-01-0010"}])
            await repository.import_source(request, user=user, impact=impact.resolve("import", "source_rows"),
                operation_id=request.client_import_id, diagnostics_id="unassigned-publication")
            run = await repository.run_queued_compute_jobs(max_jobs=10)
            assert run.completed == 5 and run.failed == 0, run.model_dump()
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            assert (await repository.run_queued_compute_jobs(max_jobs=1)).completed == 1
            before = await asyncio.to_thread(_status, postgres_dsn)
            packet = await asyncio.to_thread(_read_clients, postgres_dsn, expected_cost=130, expected_leaves=5)
            source_before = await _rows(repository, "select to_jsonb(source) as value from source_transactions source "
                "where source_key='speed_lark' and record_key=%s", (record,))
            leaf = (await _rows(repository, "select * from business_flow_projection_leaf_rows "
                "where source_key='speed_lark' and record_key=%s and is_leaf", (record,)))[0]
            assert not leaf["recognized_project_id"]
            command = MutationDryRunRequest(operation="update", entity_type="split_row", entity_id=leaf["row_id"],
                field_key="recognized_cost_code", expected_revision=leaf["output_revision"], revision_scope="row",
                client_mutation_id=uuid.uuid4().hex,
                payload={"row_id": leaf["row_id"], "field_key": "recognized_cost_code", "new_value": "01-01-0010"})
            changed = await repository.commit_mutation(command, user=user, impact=impact.resolve("update", "split_row"),
                operation_id=command.client_mutation_id, diagnostics_id="unassigned-code-edit")
            financial = next(job for job in changed.queued_jobs if job.job_type == "recalculate_project_rollups")
            run = await repository.run_queued_compute_jobs(max_jobs=3)
            assert run.completed == 3 and run.failed == 0, run.model_dump()
            pending = (await _rows(repository, "select status,project_ids,source_batch_id,request_scope "
                "from business_compute_jobs where job_id=%s", (financial.job_id,)))[0]
            assert pending["status"] == "queued" and pending["project_ids"] == [] and not pending["source_batch_id"]
            assert pending["request_scope"]["source_records"] == [{"source_key": "speed_lark", "record_key": record}]
            assert await asyncio.to_thread(_status, postgres_dsn) == before
            assert await asyncio.to_thread(_admit, postgres_dsn) == "ready"
            assert await asyncio.to_thread(_read_clients, postgres_dsn, expected_cost=130, expected_leaves=5) == packet
            run = await repository.run_queued_compute_jobs(max_jobs=1)
            assert run.completed == 1 and run.failed == 0, run.model_dump()
            after = await asyncio.to_thread(_status, postgres_dsn)
            assert after["state"] == "ready" and after["financial_revision"] > before["financial_revision"]
            assert after["input_proof"] == before["input_proof"] and after["financial_values"] == before["financial_values"]
            assert await asyncio.to_thread(_admit, postgres_dsn) == "ready"
            assert await asyncio.to_thread(_read_clients, postgres_dsn, expected_cost=130, expected_leaves=5) == packet
            assert await _rows(repository, "select to_jsonb(source) as value from source_transactions source "
                "where source_key='speed_lark' and record_key=%s", (record,)) == source_before
            assert await _rows(repository, "select recognized_cost_code from split_rows where row_id=%s", (leaf["row_id"],)) == [
                {"recognized_cost_code": "01-01-0010"}]
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("interruption", ["cancel", "reclaimed", "failure"])
def test_materialization_interruption_keeps_financial_seal_without_partial_head(postgres_dsn, monkeypatch, interruption):
    import business_api.project_facts_publication as publication
    from business_api.models import ComputeJobStartRequest
    from business_api.read_models import ReadModelUnavailable

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    entered, release = None, None
    prepare = publication.prepare_project_facts

    async def paused(*args, **kwargs):
        packet = await prepare(*args, **kwargs)
        entered.set()
        await release.wait()
        if interruption == "failure":
            raise ReadModelUnavailable("injected materialization failure")
        return packet

    monkeypatch.setattr(publication, "prepare_project_facts", paused)

    async def scenario():
        nonlocal entered, release
        entered, release = asyncio.Event(), asyncio.Event()
        repository = PostgresBusinessRepository(postgres_dsn)
        running = None
        try:
            await _initial_financial(repository)
            sealed = await asyncio.to_thread(_status, postgres_dsn)
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            jobs = await _rows(repository, "select job_id from business_compute_jobs where job_type=%s",
                               (MATERIALIZE_PROJECT_FACTS_JOB,))
            job_id = jobs[0]["job_id"]
            if interruption == "failure":
                async with repository._pool.connection() as conn:
                    await conn.execute("update business_compute_jobs set max_attempts=1 where job_id=%s", (job_id,))
            running = asyncio.create_task(repository.run_queued_compute_jobs(max_jobs=1))
            await asyncio.wait_for(entered.wait(), 10)
            if interruption == "cancel":
                result = await repository.cancel_compute_job(job_id,
                    user=UserContext(user_id="cancel-reader", role="super_admin"))
                assert result.cancel_requested_at
            elif interruption == "reclaimed":
                async with repository._pool.connection() as conn:
                    await conn.execute("update business_compute_jobs set lease_token='replacement-token',"
                                       "lease_owner='replacement-owner',attempts=attempts+1 where job_id=%s", (job_id,))
                retained = await _rows(repository, "select to_jsonb(job) as value from business_compute_jobs job where job_id=%s", (job_id,))
            release.set()
            if interruption == "cancel":
                run = await asyncio.wait_for(running, 10)
                assert len(run.items) == 1 and run.items[0].status == "cancelled", run.model_dump()
                with pytest.raises(ReadModelUnavailable):
                    await asyncio.to_thread(_admit, postgres_dsn)
            elif interruption == "reclaimed":
                with pytest.raises(RuntimeError, match="lease was lost"):
                    await asyncio.wait_for(running, 10)
                assert await _rows(repository, "select to_jsonb(job) as value from business_compute_jobs job where job_id=%s", (job_id,)) == retained
            else:
                run = await asyncio.wait_for(running, 10)
                assert run.failed == 1 and run.completed == 0, run.model_dump()
                with pytest.raises(ReadModelUnavailable):
                    await asyncio.to_thread(_admit, postgres_dsn)
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
            assert await _rows(repository, "select project_id from business_project_runtime_snapshots") == []
            assert await asyncio.to_thread(_status, postgres_dsn) == sealed
            if interruption != "reclaimed":
                # The existing explicit single-project compute command is the
                # recovery action; GET never creates an unbounded retry loop.
                monkeypatch.setattr(publication, "prepare_project_facts", prepare)
                command = ComputeJobStartRequest(job_type="recalculate_project_rollups",
                    project_ids=["project-1"], idempotency_key=uuid.uuid4().hex)
                await repository.queue_compute_job(command, user=UserContext(user_id="repair-reader", role="super_admin"),
                    operation_id=command.idempotency_key, diagnostics_id="repair-project-materialization")
                run = await repository.run_queued_compute_jobs(max_jobs=1)
                assert run.completed == 1 and run.failed == 0, run.model_dump()
                repaired = await asyncio.to_thread(_status, postgres_dsn)
                assert repaired["state"] == "ready" and repaired["input_hash"] != sealed["input_hash"]
                assert repaired["financial_values"] == sealed["financial_values"]
                assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
                run = await repository.run_queued_compute_jobs(max_jobs=1)
                assert run.completed == 1 and run.failed == 0, run.model_dump()
                await asyncio.to_thread(_read_clients, postgres_dsn)
                assert (await _rows(repository, "select status from business_compute_jobs where job_id=%s", (job_id,))) == [
                    {"status": "cancelled" if interruption == "cancel" else "dead"}]
        finally:
            release.set()
            if running is not None and not running.done():
                await running
            await repository._pool.close()

    _run_async(scenario())


def test_queued_old_directory_target_finishes_superseded_without_false_head(postgres_dsn, monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            old = await asyncio.to_thread(_status, postgres_dsn)
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            jobs = await _rows(repository, "select job_id from business_compute_jobs where job_type=%s",
                               (MATERIALIZE_PROJECT_FACTS_JOB,))
            assert len(jobs) == 1
            changed = await _commit(repository, UserContext(user_id="directory-editor", role="super_admin"),
                "vendor_master", "A", payload={"field_key": "supplier_name", "new_value": "Updated recipient"})
            assert changed.queued_jobs
            run = await repository.run_queued_compute_jobs(max_jobs=20)
            assert run.items and all(item.status == "succeeded" for item in run.items), run.model_dump()
            terminal = await _rows(repository, "select status,output_detail,attempts from business_compute_jobs where job_id=%s",
                                   (jobs[0]["job_id"],))
            assert terminal[0]["status"] == "succeeded" and terminal[0]["output_detail"]["superseded"] is True
            assert terminal[0]["attempts"] == 1
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
            current = await asyncio.to_thread(_status, postgres_dsn)
            assert current["state"] == "ready" and current["input_hash"] != old["input_hash"]
            assert await asyncio.to_thread(_admit, postgres_dsn) == "pending"
            run = await repository.run_queued_compute_jobs(max_jobs=2)
            assert len(run.items) == 1 and run.items[0].status == "succeeded", run.model_dump()
            facts, _digest, _revision, _views = await asyncio.to_thread(_read_clients, postgres_dsn)
            assert "Updated recipient" in {row["label"] for row in facts["presentation_context"]
                                           ["candidate_sources"]["vendor_master"]["options"]}
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_deferred_bootstrap_repairs_unsealed_inputs_without_requiring_fact_heads(postgres_dsn, monkeypatch):
    from business_api import recovery_inputs
    from business_api.compute_projection_jobs import ensure_required_projection_bootstrap_jobs

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    queued = await ensure_required_projection_bootstrap_jobs(cur)
                    assert "recalculate_project_rollups" in queued
            run = await repository.run_queued_compute_jobs(max_jobs=20)
            assert run.items and all(item.status == "succeeded" for item in run.items), run.model_dump()
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    assert await ensure_required_projection_bootstrap_jobs(cur) == ()
                    await cur.execute("savepoint unsealed_project")
                    # Reproduce an old unsealed publication without weakening
                    # the new immutable version and seal table permissions.
                    await cur.execute("insert into business_project_rollup_snapshot_rows "
                        "(output_revision,org_id,project_id,values) "
                        "select output_revision,org_id,project_id,values from business_project_financial_snapshot_read "
                        "where output_revision=(select max(output_revision) from business_project_rollup_outputs)")
                    await cur.execute("update business_project_rollup_outputs set storage_schema='legacy' "
                        "where output_revision=(select max(output_revision) from business_project_rollup_outputs)")
                    # Output corruption alone cannot renew a consumed input/rule
                    # budget, including a previously successful bootstrap audit.
                    assert await ensure_required_projection_bootstrap_jobs(cur) == ()
                    with monkeypatch.context() as repaired_rules:
                        repaired_rules.setattr(recovery_inputs, "RECOVERY_RULES_VERSION", "test.unsealed-repair.v2")
                        assert await ensure_required_projection_bootstrap_jobs(cur) == ("recalculate_project_rollups",)
                    await cur.execute("rollback to savepoint unsealed_project")
                    assert await ensure_required_projection_bootstrap_jobs(cur) == ()
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("historical_state", ["exhausted_queued", "expired_leased", "expired_running"])
def test_bootstrap_normalizes_failed_history_before_target_only_successor_publication(
        postgres_dsn, monkeypatch, historical_state):
    from business_api.compute_projection_jobs import ensure_required_projection_bootstrap_jobs

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        historical_job = f"history-{historical_state}"
        original_error = "synthetic deterministic input failure"
        try:
            await _initial_financial(repository)
            assert (await asyncio.to_thread(_status, postgres_dsn))["state"] == "ready"
            async with repository._pool.connection() as conn:
                scope = {"scope_version": 2, "scope_kind": "projects",
                         "write_project_ids": ["project-1"], "comparison_project_ids": ["project-1"],
                         "publication_mode": DEFERRED_PUBLICATION_MODE}
                status = "queued" if historical_state == "exhausted_queued" else historical_state.removeprefix("expired_")
                await _queue_job(conn, historical_job, ["project-1"], status=status, request_scope=scope)
                if historical_state == "exhausted_queued":
                    await conn.execute("update business_compute_jobs set attempts=max_attempts,last_error=%s "
                                       "where job_id=%s", (original_error, historical_job))
                else:
                    dependency = f"dependency-{historical_state}"
                    await _queue_job(conn, dependency, ["project-1"], status="dead",
                                     job_type="rebuild_vendor_resolution", request_scope=scope)
                    await conn.execute("update business_compute_jobs set operation_id=%s,attempts=1,"
                        "lease_expires_at=clock_timestamp()-interval '1 minute',last_error=%s where job_id=%s",
                        (dependency, original_error, historical_job))
            assert (await asyncio.to_thread(_status, postgres_dsn))["state"] == "failed"

            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    assert "recalculate_project_rollups" in await ensure_required_projection_bootstrap_jobs(cur)
            retained = await _rows(repository, "select status,last_error,lease_expires_at from business_compute_jobs "
                                   "where job_id=%s", (historical_job,))
            assert retained == [{"status": "dead", "last_error": original_error, "lease_expires_at": None}]
            successors = await _rows(repository, "select job.job_id from business_compute_jobs job "
                "join business_mutations audit using(audit_id) where audit.entity_type='compute_projection' "
                "and audit.operation='bootstrap' order by job.job_id")
            successor_ids = tuple(row["job_id"] for row in successors)
            assert successor_ids and historical_job not in successor_ids
            run = await repository.run_queued_compute_jobs(max_jobs=20, target_job_ids=successor_ids)
            assert run.completed == len(successor_ids) and not run.failed, run.model_dump()
            assert (await asyncio.to_thread(_status, postgres_dsn))["state"] == "ready"

            proof = (await _rows(repository, "select input_proof from business_project_financial_snapshot_read "
                "where org_id='local' and project_id='project-1' order by output_revision desc limit 1"))[0]["input_proof"]
            if proof["schema_version"] == 2:
                covered = (await _rows(repository, "select job_ids from business_project_terminal_coverage "
                    "where org_id='local' and content_hash=%s", (proof["publication"]["terminal_coverage_hash"],)))[0]["job_ids"]
            else:
                covered = proof["publication"]["included_terminal_jobs"]
            assert historical_job in covered
            assert await _rows(repository, "select status,last_error,lease_expires_at from business_compute_jobs "
                               "where job_id=%s", (historical_job,)) == retained
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    assert await ensure_required_projection_bootstrap_jobs(cur) == ()
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_batched_sealed_metadata_matches_each_original_project_reader(postgres_dsn):
    from business_api.analysis_projections import _metadata
    from business_api.project_analysis_outputs import (
        _build_with_transaction_reader,
        _financial_publication_metadata,
    )

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                await conn.execute("insert into cloud_project_master(org_id,project_id,project_name,revision) "
                                   "values('local','metadata-peer','Metadata peer',7)")
                await conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name,revision) values "
                                   "('metadata-a','local','project-1','A',11),('metadata-b','local','metadata-peer','B',13),"
                                   "('metadata-empty','local','metadata-peer','Empty',17)")
                await conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,revision,is_deleted) values "
                                   "('metadata-own','local','metadata-a','project-1',2,0),"
                                   "('metadata-other','local','metadata-a','metadata-peer',3,0),"
                                   "('metadata-null','local','metadata-b',null,5,0),"
                                   "('metadata-empty','local','metadata-b','',7,0),"
                                   "('metadata-deleted','local','metadata-b','project-1',99,1)")
                async with conn.cursor() as cur:
                    def compare(fetchall):
                        projects = ("metadata-peer", "project-1")
                        queries = []
                        query_params = []
                        def counted(sql, params):
                            queries.append(sql)
                            query_params.append(params)
                            return fetchall(sql, params)
                        grouped = _financial_publication_metadata(counted, org_id="local", project_ids=projects)
                        assert len(queries) == 2, "metadata must not repeat global revision aggregates per project"
                        assert all(not value for value in query_params[0] if isinstance(value, list)), (
                            "shared metadata must not aggregate project bindings a second time")
                        assert grouped == {project: _metadata(fetchall, org_id="local", view_key="cost_code",
                            project_ids=(project,), prepared_project_revision=1) for project in projects}
                    await _build_with_transaction_reader(cur, compare)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_financial_seal_reuses_verified_ledger_comparison_without_a_fact_head(postgres_dsn, monkeypatch):
    from dataclasses import asdict

    from psycopg.types.json import Jsonb

    import business_api.ledger_comparison_refresh as ledger
    from business_api.ledger_projection import comparison_content_hash
    from costflow.services.financial_ledger import RULE_VERSION, PaymentLine

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    compared = []
    original = ledger.compare_ledger

    def counted(*args, **kwargs):
        compared.append(kwargs["project_id"])
        return original(*args, **kwargs)

    monkeypatch.setattr(ledger, "compare_ledger", counted)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            line = PaymentLine(str(uuid.uuid4()), "Payments", 1, "-50", payee="Recipient A", ledger_type="Ramp")
            async with repository._pool.connection() as conn:
                await conn.execute("insert into business_financial_ledgers(org_id,project_id,version_id,rule_version,"
                    "ledger_lines,flow_content_hash,updated_by) values('local','project-1','v1',%s,%s,'initial','test')",
                    (RULE_VERSION, Jsonb([asdict(line)])))

            async def publish():
                async with repository._pool.connection() as conn:
                    await _queue_job(conn, uuid.uuid4().hex, [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
                result = await repository.run_queued_compute_jobs(max_jobs=1)
                assert result.completed == 1 and result.failed == 0, result.model_dump()
                assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
                rows = await _rows(repository, "select * from business_financial_ledger_comparisons "
                    "where project_id='project-1' and is_deleted=0 order by row_kind,row_id")
                assert rows
                state = await asyncio.to_thread(_status, postgres_dsn)
                assert state["state"] == "ready"
                assert state["input_proof"]["publication"]["ledger_comparison_hash"] == comparison_content_hash(rows)
                return rows

            first = await publish()
            assert compared == ["project-1"]
            assert await publish() == first
            assert compared == ["project-1"], "A valid F seal must certify comparison reuse before any desktop head exists"
            async with repository._pool.connection() as conn:
                # A valid input identity alone must not bless damaged cached
                # annotations. The stored full content still gets verified.
                await conn.execute("update business_financial_ledger_comparisons set reason='damaged-cache' "
                                   "where project_id='project-1' and is_deleted=0")
            restored = await publish()
            assert len(compared) == 2
            assert comparison_content_hash(restored) == comparison_content_hash(first)
            await _commit(repository, UserContext(user_id="directory-editor", role="super_admin"),
                "vendor_master", "A", payload={"field_key": "supplier_name", "new_value": "Recipient A renamed"})
            result = await repository.run_queued_compute_jobs(max_jobs=10)
            assert result.items and result.failed == 0, result.model_dump()
            assert len(compared) > 2, "A real protected directory change must invalidate the comparison input identity"
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_successful_global_repair_covers_prior_failed_source_financial_scope(postgres_dsn, monkeypatch):
    import business_api.project_analysis_outputs as outputs
    from business_api.impact import ImpactGraph
    from business_api.models import SourceImportRequest
    from business_api.read_models import ReadModelUnavailable

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    metadata = outputs._financial_publication_metadata

    def unavailable(*_args, **_kwargs):
        raise ReadModelUnavailable("injected financial publication failure")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            request = SourceImportRequest(source_kind="source_rows", source_key="speed_lark", base_revision=0,
                client_import_id=uuid.uuid4().hex, import_mode="snapshot", rows=[{
                    "record_key": "speed_lark:request:failed-publication", "request_no": "202609090002",
                    "amount": "200", "flow_split_amount": "200", "payee": "Recipient A", "status": "Approved",
                    "flow_type": "Speed Lark", "desc_project": "Published project", "desc_cost_code": "01-01-0010",
                    "sw_project_addr": "Published project", "sw_cost_code": "01-01-0010"}])
            imported = await repository.import_source(request, user=UserContext(user_id="repair-source", role="super_admin"),
                impact=ImpactGraph().resolve("import", "source_rows"), operation_id=request.client_import_id,
                diagnostics_id="failed-source-publication")
            failed_id = next(job.job_id for job in imported.queued_jobs if job.job_type == "recalculate_project_rollups")
            async with repository._pool.connection() as conn:
                await conn.execute("update business_compute_jobs set max_attempts=1 where job_id=%s", (failed_id,))
            monkeypatch.setattr(outputs, "_financial_publication_metadata", unavailable)
            run = await repository.run_queued_compute_jobs(max_jobs=5)
            assert run.completed == 4 and run.failed == 1, run.model_dump()
            failed = await _rows(repository, "select status,source_batch_id,project_ids from business_compute_jobs where job_id=%s", (failed_id,))
            assert failed[0]["status"] == "dead" and failed[0]["source_batch_id"]
            assert failed[0]["project_ids"] == ["project-1"], "the persisted source scope must exclude the peer"
            assert (await asyncio.to_thread(_status, postgres_dsn))["state"] == "failed"
            assert (await asyncio.to_thread(_status, postgres_dsn, "deferred-peer"))["state"] == "ready"
            monkeypatch.setattr(outputs, "_financial_publication_metadata", metadata)
            async with repository._pool.connection() as conn:
                await _queue_job(conn, uuid.uuid4().hex, [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            run = await repository.run_queued_compute_jobs(max_jobs=1)
            assert run.completed == 1 and run.failed == 0, run.model_dump()
            for project in ("project-1", "deferred-peer"):
                status = await asyncio.to_thread(_status, postgres_dsn, project)
                assert status["state"] == "ready"
                assert (failed_id in status["included_terminal_jobs"]) == (project == "project-1")
            assert (await _rows(repository, "select status from business_compute_jobs where job_id=%s", (failed_id,))) == [{"status": "dead"}]
            assert await _rows(repository, "select project_id from business_project_analysis_heads") == []
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("project_count,history_count,retired_count", [(8, 128, 4096), (438, 2219, 0)])
def test_terminal_history_keeps_batch_status_reads_bounded(
    postgres_dsn, monkeypatch, record_property, project_count, history_count, retired_count,
):
    """Wide historical scopes must not be detoasted for every project read."""
    import hashlib

    from business_api.deferred_project_publication import read_project_input_statuses

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    # Real project names and IDs need not sort identically in PostgreSQL's
    # locale and Python. Keep the batch membership and return order exact.
    projects = ["project-1", "deferred-peer", "Z-history-peer", "a-history-peer",
                *(f"history-peer-{i}" for i in range(project_count - 4))]
    history = [f"covered-history-{i}" for i in range(history_count)]
    historical_scope = projects + [hashlib.sha256(f"retired-project-{i}".encode()).hexdigest()
                                   for i in range(retired_count)]

    def read_batch():
        work = []
        expansions = []
        with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
            conn.execute("set transaction isolation level repeatable read read only")

            def measured(sql, args):
                plan = conn.execute("explain (analyze, buffers, format json) " + sql, args).fetchone()["QUERY PLAN"][0]["Plan"]
                work.append(plan.get("Shared Hit Blocks", 0) + plan.get("Shared Read Blocks", 0))
                if "pending_jobs as materialized" in sql:
                    def count_expansion(node):
                        if node.get("Node Type") == "Function Scan" and node.get("Alias") in {"terminal", "shared_terminal"}:
                            expansions.append(node["Actual Rows"] * node["Actual Loops"])
                        for child in node.get("Plans", []):
                            count_expansion(child)
                    count_expansion(plan)
                return conn.execute(sql, args).fetchall()

            states = read_project_input_statuses(measured, org_id="local", project_ids=projects)
        return states, sum(work), sum(expansions)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                for project in projects[2:]:
                    await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                       "values('local',%s,%s)", (project, project))
                    await _show_fixture_projects_in_cost_summary(conn)
                for job_id in history:
                    await _queue_job(conn, job_id, historical_scope, status="dead")
                await _queue_job(conn, "cover-terminal-history", [],
                                 request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            run = await repository.run_queued_compute_jobs(max_jobs=1)
            assert run.completed == 1 and run.failed == 0, run.model_dump()
            states, blocks, expanded_ids = await asyncio.to_thread(read_batch)
            record_property("terminal_coverage_project_count", len(projects))
            record_property("terminal_ids_expanded_by_batch_sql", expanded_ids)
            assert expanded_ids == len(history), "one shared coverage must be expanded once per batch"
            assert list(states) == sorted(projects)
            assert all(row["state"] == "ready" for row in states.values())
            assert all(set(history).issubset(row["included_terminal_jobs"])
                       for row in states.values())
            refs = {row["input_proof"]["publication"]["terminal_coverage_hash"] for row in states.values()}
            assert len(refs) == 1
            assert len({id(row["included_terminal_jobs"]) for row in states.values()}) == 1
            assert all("included_terminal_jobs" not in row["input_proof"]["publication"] for row in states.values())
            async with repository._pool.connection() as conn:
                shared = await (await conn.execute("select count(*) as count from business_project_terminal_coverage "
                    "where content_hash=any(%s::text[])", (list(refs),))).fetchone()
                assert shared["count"] == 1
            # This bounds actual database work, independently of wall-clock
            # speed and planner node names. The old query repeatedly fetched
            # each wide TOAST value despite every terminal job being covered.
            if retired_count:
                assert blocks < 5000, f"batch status reread historical scopes: {blocks} shared blocks"

            async with repository._pool.connection() as conn:
                await _queue_job(conn, "new-project-work", ["project-1"])
                await _queue_job(conn, "new-uncovered-failure", ["deferred-peer"], status="dead")
            assert (await asyncio.to_thread(_status, postgres_dsn, "project-1"))["state"] == "pending"
            assert (await asyncio.to_thread(_status, postgres_dsn, "deferred-peer"))["state"] == "failed"
            assert (await asyncio.to_thread(_status, postgres_dsn, projects[-1]))["state"] == "ready"
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("mode", ["missing", "corrupt", "corrupt-null", "legacy"])
def test_financial_coverage_reference_validation_and_legacy_read(postgres_dsn, monkeypatch, mode):
    from psycopg.types.json import Jsonb

    from business_api.change_events import canonical_content_hash
    from business_api.deferred_project_publication import read_project_input_statuses
    from business_api.project_financial_versions import publish_versions
    from business_api.project_rollup_jobs import PreparedProjectRollup
    from business_api.read_models import ReadModelUnavailable

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    def read_state(include_values):
        with Connection.connect(postgres_dsn, row_factory=dict_row) as conn:
            conn.execute("set transaction isolation level repeatable read read only")
            return read_project_input_statuses(lambda sql, args: conn.execute(sql, args).fetchall(),
                org_id="local", project_ids=("project-1",), include_financial_values=include_values)["project-1"]

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            async with repository._pool.connection() as conn:
                row = await (await conn.execute("select values,input_proof,output_revision from business_project_financial_snapshot_read "
                    "where project_id='project-1' order by output_revision desc limit 1")).fetchone()
                proof = row["input_proof"]
                assert proof["schema_version"] == 2
                ref = proof["publication"]["terminal_coverage_hash"]
                if mode == "missing":
                    proof["publication"]["terminal_coverage_hash"] = "0" * 64
                elif mode in {"corrupt", "corrupt-null"}:
                    await conn.execute("update business_project_terminal_coverage set job_ids=%s "
                                       "where content_hash=%s", (Jsonb(["unverified"] if mode == "corrupt" else [None]), ref))
                else:
                    coverage = await (await conn.execute("select job_ids from business_project_terminal_coverage "
                                                         "where content_hash=%s", (ref,))).fetchone()
                    proof["schema_version"] = 1
                    del proof["publication"]["terminal_coverage_hash"]
                    proof["publication"]["included_terminal_jobs"] = coverage["job_ids"]
                if mode not in {"corrupt", "corrupt-null"}:
                    async with conn.cursor() as cur:
                        await publish_versions(cur, job_id="coverage-reader-test", prepared=PreparedProjectRollup(
                            project_ids=("project-1",), values_by_project={"project-1": row["values"]}),
                            seals={"project-1": {"proof": proof, "hash": canonical_content_hash(proof)}},
                            current_revision=row["output_revision"], output_revision=row["output_revision"] + 1)
            for include_values in (True, False):
                if mode == "legacy":
                    state = await asyncio.to_thread(read_state, include_values)
                    assert state["state"] == "ready" and state["input_proof"] == proof
                else:
                    with pytest.raises(ReadModelUnavailable, match="coverage"):
                        await asyncio.to_thread(read_state, include_values)
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("version_field", [False, True])
@pytest.mark.parametrize("corrupt", [False, True])
def test_legacy_financial_conversion_validates_original_history(postgres_dsn, version_field, corrupt):
    from psycopg.types.json import Jsonb

    from business_api.change_events import canonical_content_hash
    from business_api.project_financial_versions import publish_versions
    from business_api.project_rollup_jobs import PreparedProjectRollup

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            values = {key: {"summary_cost": cost, **({"financial_output_revision": 1} if version_field else {})}
                      for key, cost in (("A", 100), ("B", 200))}
            digest = canonical_content_hash([{"project_id": key, "values": value} for key, value in values.items()])
            async with repository._pool.connection() as conn:
                await conn.execute("insert into business_projection_revisions(projection_key,revision) "
                                   "values('project_rollup',1) on conflict(projection_key) do update set revision=1")
                await conn.execute("insert into business_project_rollup_outputs "
                    "(output_revision,job_id,job_type,project_ids,row_count,content_hash) "
                    "values(1,'legacy-version-test','recalculate_project_rollups','[\"A\",\"B\"]',2,%s)",
                    ("0" * 64 if corrupt else digest,))
                for key, value in values.items():
                    await conn.execute("insert into business_project_rollup_snapshot_rows "
                        "(output_revision,org_id,project_id,values) values(1,'local',%s,%s)", (key, Jsonb(value)))
            prepared = PreparedProjectRollup(project_ids=("A",), values_by_project={"A": {"summary_cost": 110}})
            async def publish():
                async with repository._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        return await publish_versions(cur, job_id="converted-version-test", prepared=prepared,
                            seals=None, current_revision=1, output_revision=2)
            if corrupt:
                with pytest.raises(RuntimeError, match="baseline content hash mismatch"):
                    await publish()
                assert await _rows(repository, "select * from business_project_financial_versions") == []
                assert await _rows(repository, "select * from business_project_financial_publications") == []
            else:
                assert await publish() == 2
                latest = await _rows(repository, "select project_id,values from business_project_financial_current_read order by project_id")
                assert latest == [{"project_id": "A", "values": {"summary_cost": 110, "financial_output_revision": 2}},
                                  {"project_id": "B", "values": {"summary_cost": 200, "financial_output_revision": 1}}]
            historical = await _rows(repository, "select project_id,values from business_project_financial_snapshot_read "
                                     "where output_revision=1 order by project_id")
            assert historical == [{"project_id": key, "values": value} for key, value in values.items()]
        finally:
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("old_root", [False, True])
def test_financial_reference_root_rejects_corruption_and_reads_old_root(postgres_dsn, monkeypatch, old_root):
    from business_api.change_events import canonical_content_hash

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            historical = await _rows(repository, "select project_id,values from business_project_financial_snapshot_read "
                                     "where output_revision=1 order by project_id")
            versions = await _rows(repository, "select * from business_project_financial_versions order by project_id")
            async with repository._pool.connection() as conn:
                await conn.execute("update business_project_rollup_outputs set content_hash_schema=%s,content_hash=%s "
                    "where output_revision=1", ("project_values.v1" if old_root else "project_refs.v1",
                    canonical_content_hash(historical) if old_root else "0" * 64))
                await _queue_job(conn, "root-transition", [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            result = await repository.run_queued_compute_jobs(max_jobs=1)
            assert result.completed == int(old_root) and result.failed == int(not old_root), result.model_dump()
            assert await _rows(repository, "select * from business_project_financial_versions order by project_id") == versions
            assert await _rows(repository, "select project_id,values from business_project_financial_snapshot_read "
                "where output_revision=1 order by project_id") == historical
            if old_root:
                assert (await _rows(repository, "select content_hash_schema from business_project_rollup_outputs "
                                               "where output_revision=2")) == [{"content_hash_schema": "project_refs.v1"}]
            else:
                assert await _rows(repository, "select output_revision from business_project_rollup_outputs") == [{"output_revision": 1}]
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("component", ["financial", "presentation"])
def test_financial_reference_reader_verifies_selected_bodies(postgres_dsn, monkeypatch, component):
    from psycopg import AsyncCursor

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)
    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            before = await _rows(repository, "select * from business_project_financial_versions order by project_id")
            async with repository._pool.connection() as conn:
                await _queue_job(conn, "body-integrity", ["project-1"], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            execute = AsyncCursor.execute
            injected = []
            async def corrupt_read(cur, query, *args, **kwargs):
                if "version.values as base_values" in str(query):
                    # Simulate corrupted read bytes using real SQL, without
                    # granting UPDATE on immutable financial/presentation rows.
                    original = "version.values as base_values" if component == "financial" else "presentation.values as presentation_values"
                    expression, alias = original.split(" as ")
                    query = str(query).replace(original, expression + " || '{\"unverified\":true}'::jsonb as " + alias)
                    injected.append(True)
                return await execute(cur, query, *args, **kwargs)
            monkeypatch.setattr(AsyncCursor, "execute", corrupt_read)
            result = await repository.run_queued_compute_jobs(max_jobs=1)
            assert injected and result.failed == 1 and result.completed == 0, result.model_dump()
            assert "body hash mismatch" in result.items[0].detail
            assert await _rows(repository, "select * from business_project_financial_versions order by project_id") == before
            assert await _rows(repository, "select output_revision from business_project_rollup_outputs") == [{"output_revision": 1}]
        finally:
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("fault", [None, "versions", "presentations", "publications", "outputs"])
def test_real_publisher_reuses_peer_versions_and_keeps_history(postgres_dsn, monkeypatch, fault):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", DEFERRED_PUBLICATION_MODE)

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _initial_financial(repository)
            initial = await _rows(repository, "select * from business_project_financial_versions order by project_id")
            assert len(initial) == 2
            initial_history = await _rows(repository, "select project_id,values from business_project_financial_snapshot_read "
                                          "where output_revision=1 order by project_id")
            peer = await _rows(repository, "select *,xmin::text as physical_revision from business_project_financial_heads "
                              "where project_id='deferred-peer'")
            async with repository._pool.connection() as conn:
                await _queue_job(conn, uuid.uuid4().hex, [], request_scope={"publication_mode": DEFERRED_PUBLICATION_MODE})
            assert (await repository.run_queued_compute_jobs(max_jobs=1)).completed == 1
            assert await _rows(repository, "select * from business_project_financial_versions order by project_id") == initial
            changed = await _commit(repository, UserContext(user_id="version-editor", role="super_admin"),
                "project_profile", "project-1", payload={"field_key": "main_living_area", "new_value": 100})
            assert changed.queued_jobs
            before_maps = await _rows(repository, "select * from business_project_financial_publications order by output_revision,project_id")
            before_outputs = await _rows(repository, "select * from business_project_rollup_outputs order by output_revision")
            from psycopg import AsyncCursor

            execute, body_scopes = AsyncCursor.execute, []
            table = "business_project_rollup_outputs" if fault == "outputs" else "business_project_financial_" + (fault or "")
            async def fail_write(cur, query, *args, **kwargs):
                if "version.values as base_values" in str(query):
                    body_scopes.append(args[0][2])
                if fault and str(query).startswith("insert into " + table):
                    raise RuntimeError("injected financial storage failure")
                return await execute(cur, query, *args, **kwargs)
            monkeypatch.setattr(AsyncCursor, "execute", fail_write)
            result = await repository.run_queued_compute_jobs(max_jobs=10)
            if fault:
                assert result.failed > 0, result.model_dump()
                assert await _rows(repository, "select * from business_project_financial_versions order by project_id") == initial
                assert await _rows(repository, "select * from business_project_financial_publications order by output_revision,project_id") == before_maps
                assert await _rows(repository, "select * from business_project_rollup_outputs order by output_revision") == before_outputs
                return
            assert result.failed == 0 and result.completed > 0, result.model_dump()
            assert body_scopes == [["project-1"]], "peer bodies must not be decoded for a scoped publication"
            versions = await _rows(repository, "select * from business_project_financial_versions order by project_id,financial_revision")
            assert len(versions) == 3
            assert await _rows(repository, "select *,xmin::text as physical_revision from business_project_financial_heads "
                              "where project_id='deferred-peer'") == peer
            assert await _rows(repository, "select * from business_project_rollup_snapshot_rows") == []
            assert await _rows(repository, "select * from business_project_rollup_rows") == []
            historical = await _rows(repository, "select project_id,values from business_project_financial_snapshot_read "
                                     "where output_revision=1 order by project_id")
            assert historical == initial_history
            assert (await asyncio.to_thread(_status, postgres_dsn, "project-1"))["state"] == "ready"
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_financial_leaf_read_uses_one_scoped_query_and_keeps_sibling_amount(postgres_dsn, record_testsuite_property):
    import json

    from business_api.analysis_projections import read_cost_scope_flow_rows
    from business_api.financial_edit import read_financial_edit_leaf
    from business_api.project_analysis_outputs import _build_with_transaction_reader

    class CountedCursor:
        def __init__(self, cursor):
            self.cursor = cursor
            self.calls = 0
        async def execute(self, *args, **kwargs):
            self.calls += 1
            self.last_query = args
            return await self.cursor.execute(*args, **kwargs)
        async def fetchall(self):
            return await self.cursor.fetchall()

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    counted = CountedCursor(cur)
                    first = await read_financial_edit_leaf(counted, org_id="local", row_id="published-1-0")
                    first_query = counted.last_query
                    assert counted.calls == 1
                    assert first["split_amount"] == 25 and "identity_count" not in first
                    sibling = await read_financial_edit_leaf(counted, org_id="local", row_id="published-1-1")
                    assert counted.calls == 2 and sibling["split_amount"] == 25
                    assert first["source_key"] == sibling["source_key"] and first["record_key"] == sibling["record_key"]
                    for org, row in (("other-org", "published-1-0"), ("local", "absent-leaf")):
                        with pytest.raises(ValueError, match="authority is unavailable"):
                            await read_financial_edit_leaf(counted, org_id=org, row_id=row)
                    assert counted.calls == 4
                    await cur.execute("explain (analyze, buffers, format json) " + first_query[0], first_query[1])
                    explanation = (await cur.fetchone())["QUERY PLAN"][0]
                    record_testsuite_property("scalar_financial_server_query", json.dumps({
                        "planning_ms": explanation["Planning Time"], "execution_ms": explanation["Execution Time"],
                        "returned_rows": explanation["Plan"]["Actual Rows"],
                    }))
                    def compare_display(fetchall):
                        complete = read_cost_scope_flow_rows(fetchall, org_id="local", project_ids=("project-1",),
                                                            include_non_dynamic=True)
                        for target in (first, sibling):
                            captured = []
                            def exact_reader(sql, params, captured=captured):
                                captured.append((sql, params))
                                return fetchall(sql, params)
                            exact = read_cost_scope_flow_rows(exact_reader, org_id="local", project_ids=("project-1",),
                                leaf_identity=(target["source_key"], target["record_key"], target["row_id"]),
                                include_non_dynamic=True)
                            assert exact == [row for row in complete if row["row_id"] == target["row_id"]]
                            assert len(exact) == 1 and exact[0]["split_amount"] == 25
                            assert len(captured) == 1
                            sql, params = captured[0]
                            assert "canonical_flow_cost_facts_row_leaves as materialized" in sql
                            assert "join selected_scope_rows selected" not in sql
                            assert "selected_scope_rows as" not in sql
                            assert params[:3] == ("local", [target["row_id"]], "local")
                            # A read-only EXPLAIN separates PostgreSQL planning/
                            # execution from driver and transport waiting. Do
                            # not persist plan text or bound business values.
                            explanation = fetchall("explain (analyze, buffers, format json) " + sql, params)[0]["QUERY PLAN"][0]
                            record_testsuite_property("scalar_display_server_query", json.dumps({
                                "planning_ms": explanation["Planning Time"],
                                "execution_ms": explanation["Execution Time"],
                                "returned_rows": explanation["Plan"]["Actual Rows"],
                            }))
                        for project, identity in (
                            ("absent-project", (first["source_key"], first["record_key"], first["row_id"])),
                            ("project-1", ("wrong-source", first["record_key"], first["row_id"])),
                            ("project-1", (first["source_key"], "wrong-record", first["row_id"])),
                        ):
                            assert read_cost_scope_flow_rows(fetchall, org_id="local", project_ids=(project,),
                                leaf_identity=identity, include_non_dynamic=True) == []
                    await _build_with_transaction_reader(cur, compare_display)
        finally:
            await repository._pool.close()
    _run_async(scenario())
