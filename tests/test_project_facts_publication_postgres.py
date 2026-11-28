"""A project publishes facts once; every client view uses that same generation."""

import gzip
import json
import uuid

import pytest

from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import (
    _seed,
    _show_fixture_projects_in_cost_summary,
)

postgres_dsn = _postgres_dsn


def test_project_content_index_publication_is_scoped_and_atomic(postgres_dsn, monkeypatch):
    import business_api.project_content_publication as content
    from costflow.services.project_bucket_hash import (
        project_edit_metadata,
        verify_project_bucket_manifest,
    )

    monkeypatch.setenv("BUSINESS_SCALAR_EDIT_MODE", "atomic_v1")

    async def scenario():
        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                      "values('local','peer-project','Unrelated project')")
                    await _show_fixture_projects_in_cost_summary(cur)
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": []})
                    await conn.commit()  # A later accidental UPDATE must have a different physical xmin.
                    await cur.execute("select snapshot.payload_gzip,snapshot.content_hash from business_project_analysis_heads head "
                        "join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id "
                        "and snapshot.project_id=head.project_id and snapshot.revision=head.revision "
                        "where head.project_id='project-1' and snapshot.view_key='project_facts'")
                    stored = await cur.fetchone()
                    facts = json.loads(gzip.decompress(stored["payload_gzip"]))
                    index = verify_project_bucket_manifest(facts)
                    await cur.execute("select edit_metadata from business_project_content_heads where project_id='project-1'")
                    assert (await cur.fetchone())["edit_metadata"] == project_edit_metadata(facts)
                    assert len(json.dumps(project_edit_metadata(facts)).encode()) < 4096
                    await cur.execute("select project_id,publication_revision,transfer_content_hash,manifest,xmin::text as physical "
                                      "from business_project_content_heads order by project_id")
                    heads_before = await cur.fetchall()
                    await cur.execute("select project_id,revision,content_hash from business_project_runtime_snapshots "
                                      "where view_key='project_facts' order by project_id,revision")
                    snapshots_before = await cur.fetchall()
                    head = next(row for row in heads_before if row["project_id"] == "project-1")
                    assert head["manifest"] == index.manifest()
                    assert head["publication_revision"] == int(facts["revision"])
                    assert head["transfer_content_hash"] == stored["content_hash"]
                    await cur.execute("select project_id,node_key,bucket_id,node_hash,xmin::text as physical "
                                      "from business_project_content_nodes order by project_id,node_key")
                    nodes_before = await cur.fetchall()
                    actual = {(row["bucket_id"], row["node_key"]): row["node_hash"] for row in nodes_before if row["project_id"] == "project-1"}
                    assert actual == {(number, key): value for number in range(256) for key, value in index.row_hashes(number).items()}
                    from copy import deepcopy

                    from costflow.services.flow_bucket_hash import bucket_id
                    from costflow.services.project_bucket_hash import (
                        project_bucket_index,
                        project_content_nodes,
                    )

                    candidate = deepcopy(facts)
                    candidate["leaves"][0]["split_amount"] = 35.75
                    old_nodes = {row["row_key"]: row for row in project_content_nodes(facts)}
                    upserts = [row for row in project_content_nodes(candidate) if old_nodes.get(row["row_key"]) != row]
                    assert len(upserts) == 1
                    before_nodes = [old_nodes[row["row_key"]] for row in upserts]
                    with pytest.raises(ValueError, match="before-image differs"):
                        await content.prepare_project_content_patch(cur, org_id="local", project_id="project-1",
                            expected_root=index.root, before_nodes=upserts, upserts=upserts)
                    patch = await content.prepare_project_content_patch(cur, org_id="local", project_id="project-1",
                        expected_root=index.root, before_nodes=before_nodes, upserts=upserts)
                    assert patch.changes["target_manifest"] == project_bucket_index(candidate).manifest()
                    number = bucket_id(upserts[0]["row_key"])
                    assert patch.hash_rows_read == len(index.row_hashes(number)) < index.row_count
                    assert patch.rows_read == 1 + patch.hash_rows_read and patch.sql_statement_count == 2
                    assert len(patch.changes["upserted_hashes"]) == 1 and patch.changes["deleted_node_keys"] == []
                    unchanged = await content.prepare_project_content_patch(cur, org_id="local", project_id="project-1",
                        expected_root=index.root, before_nodes=[])
                    assert unchanged.changes["target_manifest"] == index.manifest()
                    assert unchanged.rows_read == unchanged.sql_statement_count == 1
                    assert unchanged.hash_rows_read == 0
                    with pytest.raises(ValueError, match="baseline has changed"):
                        await content.prepare_project_content_patch(cur, org_id="local", project_id="project-1",
                            expected_root="0" * 64, before_nodes=before_nodes, upserts=upserts)
                    await content.persist_project_content_index(cur, org_id="local", project_id="project-1",
                        revision=int(facts["revision"]), facts=facts, digest=stored["content_hash"])
                    await cur.execute("select project_id,node_key,bucket_id,node_hash,xmin::text as physical "
                                      "from business_project_content_nodes order by project_id,node_key")
                    assert await cur.fetchall() == nodes_before, "equal hashes and peer nodes must not be physically rewritten"
                    persist = content.persist_project_content_index

                    async def fail_after_index_write(*args, **kwargs):
                        await persist(*args, **kwargs)
                        raise RuntimeError("injected content index publication failure")

                    with monkeypatch.context() as injection:
                        injection.setattr(content, "persist_project_content_index", fail_after_index_write)
                        with pytest.raises(RuntimeError, match="injected content index"):
                            async with conn.transaction():
                                await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
                    await cur.execute("select project_id,publication_revision,transfer_content_hash,manifest,xmin::text as physical "
                                      "from business_project_content_heads order by project_id")
                    assert await cur.fetchall() == heads_before
                    await cur.execute("select project_id,node_key,bucket_id,node_hash,xmin::text as physical "
                                      "from business_project_content_nodes order by project_id,node_key")
                    assert await cur.fetchall() == nodes_before
                    await cur.execute("select revision from business_project_analysis_heads where project_id='project-1'")
                    assert (await cur.fetchone())["revision"] == int(facts["revision"])
                    await cur.execute("select project_id,revision,content_hash from business_project_runtime_snapshots "
                                      "where view_key='project_facts' order by project_id,revision")
                    assert await cur.fetchall() == snapshots_before
                    with pytest.raises(TypeError):
                        patch.changes["target_manifest"]["root"] = "unverified"
                    receipt = await content.persist_project_content_patch(cur, patch, operation_id="root-edit-1")
                    assert receipt["target_delta_sequence"] == 1 and receipt["rows_written"] == 2
                    assert receipt["target_root"] == project_bucket_index(candidate).root
                    await conn.commit()
                    await cur.execute("select publication_revision,transfer_content_hash,manifest,delta_sequence,last_operation_id,edit_metadata,"
                                      "xmin::text as physical from business_project_content_heads where project_id='project-1'")
                    committed_head = await cur.fetchone()
                    assert committed_head["publication_revision"] == int(facts["revision"])
                    assert committed_head["transfer_content_hash"] == stored["content_hash"]
                    assert committed_head["manifest"] == patch.changes["target_manifest"]
                    assert committed_head["last_operation_id"] == "root-edit-1"
                    current_empty = await content.prepare_project_content_patch(cur, org_id="local", project_id="project-1",
                        expected_root=receipt["target_root"], before_nodes=[])
                    empty_receipt = await content.persist_project_content_patch(cur, current_empty, operation_id="empty-edit")
                    assert empty_receipt["target_delta_sequence"] == 1 and empty_receipt["rows_written"] == 0
                    with pytest.raises(ValueError, match="lost its baseline"):
                        await content.persist_project_content_patch(cur, patch, operation_id="stale-edit")
                    with pytest.raises(ValueError, match="lost its baseline"):
                        await content.persist_project_content_patch(cur, unchanged, operation_id="stale-empty")
                    following = deepcopy(candidate)
                    following["leaves"][0]["split_amount"] = 45.75
                    following["presentation_context"]["native"]["generated_at"] = "2026-09-13T18:00:00+00:00"
                    new_values = {row["row_key"]: row for row in project_content_nodes(following)}
                    candidate_nodes = {row["row_key"]: row for row in project_content_nodes(candidate)}
                    next_upserts = [row for key, row in new_values.items() if row != candidate_nodes.get(key)]
                    assert len(next_upserts) == 2
                    next_patch = await content.prepare_project_content_patch(cur, org_id="local", project_id="project-1",
                        expected_root=receipt["target_root"], before_nodes=[candidate_nodes[row["row_key"]] for row in next_upserts],
                        upserts=next_upserts)
                    from psycopg.types.json import Jsonb

                    corrupt_metadata = deepcopy(committed_head["edit_metadata"])
                    timestamp_key = next(key for key in corrupt_metadata if "generated_at" in key)
                    corrupt_metadata[timestamp_key]["value"] = "unbound timestamp"
                    with pytest.raises(ValueError, match="metadata differs"):
                        async with conn.transaction():
                            await cur.execute("update business_project_content_heads set edit_metadata=%s where project_id='project-1'",
                                              (Jsonb(corrupt_metadata),))
                            await content.prepare_project_content_patch(cur, org_id="local", project_id="project-1",
                                expected_root=receipt["target_root"],
                                before_nodes=[candidate_nodes[row["row_key"]] for row in next_upserts], upserts=next_upserts)

                    class FailingCursor:
                        def __getattr__(self, name):
                            return getattr(cur, name)

                        async def execute(self, sql, args):
                            await cur.execute(sql, args)
                            if sql.startswith("insert into business_project_content_nodes"):
                                raise RuntimeError("injected node write failure")

                    with pytest.raises(RuntimeError, match="injected node write"):
                        async with conn.transaction():
                            await content.persist_project_content_patch(FailingCursor(), next_patch, operation_id="root-edit-2")
                    await cur.execute("select publication_revision,transfer_content_hash,manifest,delta_sequence,last_operation_id,edit_metadata,"
                                      "xmin::text as physical from business_project_content_heads where project_id='project-1'")
                    assert await cur.fetchone() == committed_head
                    await cur.execute("select project_id,node_key,bucket_id,node_hash,xmin::text as physical "
                                      "from business_project_content_nodes order by project_id,node_key")
                    changed_nodes = await cur.fetchall()
                    expected_node = patch.changes["upserted_hashes"][0]
                    differences = [row for old, row in zip(nodes_before, changed_nodes, strict=True) if row != old]
                    assert len(differences) == 1 and differences[0]["project_id"] == "project-1"
                    assert all(differences[0][key] == value for key, value in expected_node.items())
                    next_receipt = await content.persist_project_content_patch(cur, next_patch, operation_id="root-edit-2")
                    assert next_receipt["base_delta_sequence"] == 1 and next_receipt["target_delta_sequence"] == 2
                    assert next_receipt["target_root"] == project_bucket_index(following).root
                    await cur.execute("select edit_metadata from business_project_content_heads where project_id='project-1'")
                    assert (await cur.fetchone())["edit_metadata"] == project_edit_metadata(following)
                    await content.persist_project_content_index(cur, org_id="local", project_id="project-1",
                        revision=int(facts["revision"]), facts=facts, digest=stored["content_hash"])
                    await cur.execute("select delta_sequence,last_operation_id,manifest from business_project_content_heads "
                                      "where project_id='project-1'")
                    reset = await cur.fetchone()
                    assert reset == {"delta_sequence": 0, "last_operation_id": None, "manifest": index.manifest()}
                    assert index.manifest()["schema"] == "project_bucket_root.v2"
                    from costflow.services.project_facts import project_facts_content_hash

                    legacy_root = deepcopy(facts)
                    legacy_root["bucket_manifest"] = project_bucket_index(facts, schema="project_bucket_root.v1").manifest()
                    await content.persist_project_content_index(cur, org_id="local", project_id="project-1",
                        revision=int(facts["revision"]), facts=legacy_root, digest=project_facts_content_hash(legacy_root))
                    await cur.execute("select manifest,edit_metadata from business_project_content_heads where project_id='project-1'")
                    assert await cur.fetchone() == {"manifest": verify_project_bucket_manifest(legacy_root).manifest(), "edit_metadata": None}
                    await content.persist_project_content_index(cur, org_id="local", project_id="project-1",
                        revision=int(facts["revision"]), facts=facts, digest=stored["content_hash"])
                    await cur.execute("select node_key from business_project_content_nodes where project_id='project-1'")
                    assert {row["node_key"] for row in await cur.fetchall()} == set(old_nodes)
                    legacy = {key: value for key, value in facts.items() if key != "bucket_manifest"}
                    await content.persist_project_content_index(cur, org_id="local", project_id="project-1",
                        revision=int(facts["revision"]), facts=legacy, digest=stored["content_hash"])
                    await cur.execute("select project_id from business_project_content_heads order by project_id")
                    assert [row["project_id"] for row in await cur.fetchall()] == ["peer-project"]
                    await cur.execute("select distinct project_id from business_project_content_nodes order by project_id")
                    assert [row["project_id"] for row in await cur.fetchall()] == ["peer-project"]
        finally:
            await repository._pool.close()

    _run_async(scenario())


def test_project_publication_stores_one_shared_fact_bundle(postgres_dsn):
    async def scenario():
        from costflow.services.project_fact_snapshot import materialize_project_view
        from costflow.services.project_facts import project_facts_content_hash

        repository = PostgresBusinessRepository(postgres_dsn)
        try:
            await _seed(repository)
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                                      "values('local','peer-project','Unrelated project')")
                    await _show_fixture_projects_in_cost_summary(cur)
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex,
                                                         "project_ids": ["project-1"]})
                    await cur.execute("select view_key,payload,payload_gzip,content_hash from business_project_runtime_snapshots "
                                      "where project_id='project-1'")
                    rows = await cur.fetchall()
                    assert len(rows) == 1, "five presentations must not duplicate project facts in storage"
                    row = rows[0]
                    assert row["view_key"] == "project_facts"
                    assert row["payload"] is None, "canonical facts must not retain a duplicate JSONB body"
                    facts = json.loads(gzip.decompress(row["payload_gzip"]))
                    assert facts["schema_version"] == "project_facts.v2"
                    assert row["content_hash"] == project_facts_content_hash(facts)
                    # Two real workflows (one split twice) plus one independent
                    # off-process cost; the latter must remain in every view.
                    assert len(facts["source_records"]) == 3
                    assert len(facts["leaves"]) == 4
                    for view in ("cost_code", "fee_category", "supplier", "payment", "cost_summary_detail"):
                        payload = materialize_project_view(facts, view, expected_hash=row["content_hash"],
                                                           expected_org_id="local", expected_project_id="project-1")
                        assert payload["state"] in {"ready", "verified_empty"}, payload["missing_requirements"]
                        assert payload["source_authority"]["content_hash"] == row["content_hash"]
                    await cur.execute("select count(*) as count from business_project_analysis_rows")
                    assert (await cur.fetchone())["count"] == 0, "presentation rows are client work"
            # A different project's publication advances the catalog, without
            # forcing this project's clients to redownload unchanged facts.
            async with repository._pool.connection() as conn:
                async with conn.cursor() as cur:
                    await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["peer-project"]})
                    await cur.execute("select content_hash from business_project_runtime_snapshots snapshot "
                                      "join business_project_analysis_heads head using(org_id,project_id,revision) "
                                      "where project_id='project-1' and view_key='project_facts'")
                    assert (await cur.fetchone())["content_hash"] == row["content_hash"]
            await __import__("asyncio").to_thread(_http_fact_reads, postgres_dsn)
        finally:
            await repository._pool.close()

    _run_async(scenario())


def _http_fact_reads(dsn):
    from fastapi.testclient import TestClient

    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.postgres_read_models import PostgresReadModelProvider
    from costflow.services.project_facts import project_facts_content_hash
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION
    from tests.test_analysis_projection_read_model import _Auth, _headers

    provider = PostgresReadModelProvider(dsn)
    provider.user_column_preferences = lambda *, user_id, view_key: {
        "revision": 1, "preferences": {"owner": user_id, "view": view_key}}
    app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0", supabase_url="http://kong:8000",
                              supabase_anon_key="anon"), auth_backend=_Auth(), read_model_provider=provider)
    try:
        with TestClient(app) as client:
            headers = {**_headers("user-1"), "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION}
            params = {"scope_key": "project-1", "view_key": "project_facts"}
            manifest = client.get("/runtime/snapshots/manifest", headers=headers, params=params)
            assert manifest.status_code == 200, manifest.text
            snapshot = client.get("/runtime/snapshots", headers=headers, params=params)
            assert snapshot.status_code == 200, snapshot.text
            envelope = snapshot.json()
            assert envelope["payload"]["schema_version"] == "project_facts.v1"
            assert manifest.json()["preferences"] == envelope["payload"]["preferences"]
            provider.user_column_preferences = lambda *, user_id, view_key: {
                "revision": 2, "preferences": {"owner": user_id, "view": view_key, "frozen_columns": 3}}
            changed_manifest = client.get("/runtime/snapshots/manifest", headers=headers, params=params).json()
            assert changed_manifest["content_hash"] == envelope["content_hash"]
            assert changed_manifest["preferences"]["cost_code"]["revision"] == 2
            current_headers = {**headers, "X-CostFlow-Project-Facts": "project_facts.v2"}
            current_manifest = client.get("/runtime/snapshots/manifest", headers=current_headers, params=params)
            current_snapshot = client.get("/runtime/snapshots", headers=current_headers, params=params)
            assert current_manifest.status_code == current_snapshot.status_code == 200
            current = current_snapshot.json()
            assert current["payload"]["schema_version"] == "project_facts.v2"
            assert current_manifest.json()["content_hash"] == current["content_hash"]
            assert current["content_hash"] == project_facts_content_hash(current["payload"])
            assert current["content_hash"] != envelope["content_hash"]
            assert client.get("/runtime/snapshots/manifest", headers=headers, params=params).json()["content_hash"] == envelope["content_hash"]
            assert manifest.json()["content_hash"] == envelope["content_hash"]
            assert project_facts_content_hash(envelope["payload"]) == envelope["content_hash"]
            assert envelope["payload"]["preferences"]["cost_code"]["preferences"]["owner"] == "user-1"
            assert envelope["payload"]["presentation_context"]["native"]["financial_contract"] == provider.financial_summary(
                project_ids=("project-1",), scope_key="project-1")
            for view in ("cost_code", "supplier", "fee_category", "payment", "cost_summary_detail"):
                legacy = client.get("/runtime/snapshots", headers=headers,
                                    params={**params, "view_key": view})
                assert legacy.status_code == 200, legacy.text
                assert legacy.json()["payload"]["schema_version"] == "cloud_ui_snapshot.v1"
                assert "source_authority" not in legacy.json()["payload"]
            for view in ("cost_summary", "project_info"):
                direct = client.get("/runtime/snapshots", headers=headers, params={**params, "view_key": view})
                assert direct.status_code == 200, direct.text
            jobs = provider._fetchall("select count(*) as count from business_compute_jobs "
                                     "where job_type='publish_runtime_transfer'", ())
            assert jobs[0]["count"] == 0, "opening a view must not enqueue background computation"
            queries = []
            original = provider._fetchall

            def measured(sql, params):
                queries.append(sql)
                return original(sql, params)

            provider._fetchall = measured
            try:
                generations = provider.require_runtime_project_inputs({"scope_key": "__org__",
                                                                       "project_ids": ("project-1", "peer-project")})
                assert {value[0] for value in generations} == {"project-1", "peer-project"}
                assert len(queries) == 1, "scope verification must batch projects into one metadata query"
            finally:
                provider._fetchall = original
            hidden = client.get("/runtime/snapshots", headers=headers,
                                params={**params, "scope_key": "missing-project"})
            assert hidden.status_code in {400, 403, 404, 503}
            assert "Published project" not in hidden.text
    finally:
        provider.close()
