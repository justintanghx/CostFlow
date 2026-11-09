"""Real edit/undo publication distinguishes notes from financial dependencies."""

import asyncio
import uuid

import httpx
import pytest

from business_api.app import create_app
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from costflow.services.project_fact_snapshot import materialize_project_view
from costflow.services.runtime_presentation import (
    PRESENTATION_CONTRACT_VERSION,
    cost_code_display_aliases,
)
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_project_analysis_outputs_postgres import _seed

postgres_dsn = _postgres_dsn


class _Auth:
    async def user_from_bearer(self, token):
        return UserContext(user_id=token, role="super_admin", project_ids=["project-1"])


def _command(entity, identity, field, value, **payload):
    return {"operation": "upsert", "entity_type": entity, "entity_id": identity,
            "expected_revision": 0, "client_mutation_id": uuid.uuid4().hex,
            "payload": {"project_id": "project-1", "field_key": field, "new_value": value, **payload}}


async def _start(dsn, *, contract=False):
    repository = PostgresBusinessRepository(dsn)
    await _seed(repository)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            if contract:
                await cur.execute("insert into cloud_contract_ledger(id,org_id,contract_name,project_id,contract_amount,vendor_id) "
                                  "values('note-contract','local','Labor agreement','project-1',50,'A')")
                await cur.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,scope_cost_code,split_amount,project_id) "
                                  "values('note-line','local','note-contract','01-01-0010',50,'project-1')")
                # The sibling has an explicit user choice to stay unassigned;
                # automatic matching must not replace it when its peer changes.
                await cur.execute("insert into cloud_contract_row_overrides(org_id,row_id,contract_ids_json) "
                                  "values('local','published-1-1','[]')")
            await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1"]})
    provider = PostgresReadModelProvider(dsn)
    app = create_app(_settings(), auth_backend=_Auth(), repository=repository,
                     read_model_provider=provider, session_checker=FakeSessionChecker())
    headers = {"Authorization": "Bearer note-editor", "X-CostFlow-Client-Version": "2.3.0",
               "X-CostFlow-Actor-Session-Id": "note-session",
               "X-CostFlow-Presentation-Contract": PRESENTATION_CONTRACT_VERSION}
    return repository, provider, app, headers


async def _snapshot(client, headers):
    response = await client.get("/runtime/snapshots", headers=headers,
                                params={"view_key": "project_facts", "scope_key": "project-1"})
    assert response.status_code == 200, response.text
    body = response.json()
    local = materialize_project_view(body["payload"], "cost_code", expected_hash=body["content_hash"],
                                     expected_org_id="local", expected_project_id="project-1")
    assert local["state"] == "ready", local["missing_requirements"]
    return body, local


async def _run_jobs(repository):
    result = await repository.run_queued_compute_jobs(max_jobs=10)
    assert result.items and all(item.status == "succeeded" for item in result.items), result


async def _submit(client, headers, command):
    response = await client.post("/mutations", headers={**headers, "Idempotency-Key": command["client_mutation_id"]},
                                 json=command)
    assert response.status_code == 200, response.text
    return response.json()


def test_hundred_note_api_edits_preserve_financial_versions_and_history(postgres_dsn, monkeypatch):
    import business_api.project_rollup_jobs as rollups

    async def scenario():
        repository, provider, app, headers = await _start(postgres_dsn)
        async def stored_versions():
            async with repository._pool.connection() as conn:
                return await (await conn.execute("select *,xmin::text as physical_revision "
                    "from business_project_financial_versions order by project_id,financial_revision")).fetchall()
        initial = await stored_versions()
        async with repository._pool.connection() as conn:
            initial_presentations = await (await conn.execute("select *,xmin::text as physical_revision "
                "from business_project_financial_presentations order by content_hash")).fetchall()
            initial_heads = await (await conn.execute("select *,xmin::text as physical_revision "
                "from business_project_financial_heads order by project_id")).fetchall()
        async def forbidden(*args, **kwargs):
            raise AssertionError("note edits must not recalculate financial facts")
        monkeypatch.setattr(rollups, "_load_p1_project_financial_facts", forbidden)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                expected_history = {}
                for index in range(100):
                    note = f"Historical project note {index}"
                    command = _command("project_cost_override", "project-1:override_pending_cost_note",
                                       "override_pending_cost_note", note)
                    command["expected_revision"] = index
                    await _submit(client, headers, command)
                    await _run_jobs(repository)
                    async with repository._pool.connection() as conn:
                        row = await (await conn.execute("select output_revision,values from business_project_financial_current_read "
                            "where org_id='local' and project_id='project-1'")).fetchone()
                    assert row["values"]["summary_pending_cost_note"] == note
                    expected_history[row["output_revision"]] = note
                assert len(expected_history) == 100
                assert await stored_versions() == initial
                async with repository._pool.connection() as conn:
                    retained = await (await conn.execute("select *,xmin::text as physical_revision "
                        "from business_project_financial_presentations where content_hash=any(%s::text[]) order by content_hash",
                        ([row["content_hash"] for row in initial_presentations],))).fetchall()
                    assert retained == initial_presentations
                    assert (await (await conn.execute("select count(*) as count from business_project_financial_presentations"))
                            .fetchone())["count"] == len(initial_presentations) + 100
                    assert await (await conn.execute("select *,xmin::text as physical_revision "
                        "from business_project_financial_heads order by project_id")).fetchall() == initial_heads
                    history = await (await conn.execute("select output_revision,values from business_project_financial_snapshot_read "
                        "where project_id='project-1' and output_revision=any(%s::bigint[])",
                        (list(expected_history),))).fetchall()
                assert {row["output_revision"]: row["values"]["summary_pending_cost_note"] for row in history} == expected_history
                final, _ = await _snapshot(client, headers)
                assert "Historical project note 99" in str(final["payload"]["scope"])
        finally:
            provider.close()
            await repository._pool.close()

    _run_async(scenario())


@pytest.mark.parametrize("kind", ["flow", "subject", "project", "project_type", "cost_owner"])
def test_note_api_worker_client_and_undo_preserve_financial_identity(postgres_dsn, monkeypatch, kind):
    async def scenario():
        import business_api.project_rollup_jobs as rollups

        repository, provider, app, headers = await _start(postgres_dsn)
        commands = {
            "project_type": _command("project_profile", "project-1", "project_type", "Visible note"),
            "cost_owner": _command("project_profile", "project-1", "cost_owner", "Visible note"),
            "flow": _command("cell_state", "901:remark", "remark", "Visible note", record_id=901, column="remark",
                             operation_scope="flow", affected_row_ids=["published-1-0", "published-1-1"]),
            "subject": _command("cost_code_override", "project-1:01-01-0010:unincurred_remark",
                                "unincurred_remark", "Visible note", cost_code="01-01-0010", cost_code_level=3),
            "project": _command("project_cost_override", "project-1:override_pending_cost_note",
                                "override_pending_cost_note", "Visible note"),
        }

        async def forbidden_financial_calculation(*args, **kwargs):
            raise AssertionError("a pure note must never rebuild P1 financial facts")

        monkeypatch.setattr(rollups, "_load_p1_project_financial_facts", forbidden_financial_calculation)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                before, prior = await _snapshot(client, headers)
                async with repository._pool.connection() as conn:
                    original_versions = await (await conn.execute("select *,xmin::text as physical_revision "
                        "from business_project_financial_versions order by project_id,financial_revision")).fetchall()
                financial = prior["presentation"]["metadata"]["financial_contract"]
                response = await _submit(client, headers, commands[kind])
                jobs = response["queued_jobs"]
                assert jobs and all(job["request_scope"]["financial_change"] is False for job in jobs)
                await _run_jobs(repository)
                current, local = await _snapshot(client, headers)
                assert current["content_hash"] != before["content_hash"]
                assert local["presentation"]["metadata"]["financial_contract"] == financial
                if kind == "flow":
                    leaves = [row for row in local["rows"] if row["values"].get("record_key") == "published-1"]
                    assert len(leaves) == 2 and all(row["values"]["remark"] == "Visible note" for row in leaves)
                elif kind == "subject":
                    assert any(row["values"].get("subject_unincurred_remark") == "Visible note" for row in local["rows"])
                else:
                    rows = current["payload"]["scope"]["project_financial_rows"]
                    assert any("Visible note" in row["values"].values() for row in rows)
                    summary = await asyncio.to_thread(provider._project_rollup_snapshot)
                    assert next(row for row in summary["rows"] if row["project_id"] == "project-1")[
                        "values"][{"project_type": "summary_project_type", "cost_owner": "summary_cost_owner"}.get(
                            kind, "summary_pending_cost_note")] == "Visible note"
                history = (await client.get("/edit-history", headers=headers)).json()
                undo = await client.post("/edit-history/move", headers=headers, json={"direction": "undo",
                    "target_action_id": history["undo"][0]["action_id"], "expected_revision": history["revision"],
                    "idempotency_key": uuid.uuid4().hex})
                assert undo.status_code == 200, undo.text
                await _run_jobs(repository)
                restored, restored_local = await _snapshot(client, headers)
                assert restored_local["presentation"]["metadata"]["financial_contract"] == financial
                assert "Visible note" not in str(restored["payload"]["scope"])
                if kind == "project":
                    summary = await asyncio.to_thread(provider._project_rollup_snapshot)
                    assert "Visible note" not in str(summary["rows"])
                async with repository._pool.connection() as conn:
                    assert await (await conn.execute("select *,xmin::text as physical_revision "
                        "from business_project_financial_versions order by project_id,financial_revision")).fetchall() == original_versions
        finally:
            provider.close()
            await repository._pool.close()
    _run_async(scenario())


def test_dynamic_inclusion_api_runs_project_worker_without_supplier_job(postgres_dsn):
    async def scenario():
        repository, provider, app, headers = await _start(postgres_dsn)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                _, before = await _snapshot(client, headers)
                response = await _submit(client, headers,
                    _command("cell_state", "901:include_in_dynamic", "include_in_dynamic", "no",
                             record_id=901, column="include_in_dynamic", operation_scope="flow",
                             affected_row_ids=["published-1-0", "published-1-1"]))
                jobs = response["queued_jobs"]
                assert len(jobs) == 1 and jobs[0]["request_scope"]["requires_supplier_rollup"] is False
                assert jobs[0]["request_scope"]["financial_change"] is True
                await _run_jobs(repository)
                _, after = await _snapshot(client, headers)
                old = before["presentation"]["metadata"]["financial_contract"]
                new = after["presentation"]["metadata"]["financial_contract"]
                assert old["metrics"]["incurred_cost"] == 120 and new["metrics"]["incurred_cost"] == 70
                assert new["content_hash"] != old["content_hash"]
        finally:
            provider.close()
            await repository._pool.close()
    _run_async(scenario())


def test_contract_assignment_api_reaches_project_worker_without_supplier_job(postgres_dsn):
    async def scenario():
        repository, provider, app, headers = await _start(postgres_dsn, contract=True)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                response = await _submit(client, headers, _command("contract_row_override", "published-1-0",
                                         "contract_ids", ["note-contract"]))
                assert all(job["request_scope"]["requires_supplier_rollup"] is False for job in response["queued_jobs"])
                await _run_jobs(repository)
                _, local = await _snapshot(client, headers)
                leaves = {row["values"].get("row_id"): row for row in local["rows"]}
                target = leaves["published-1-0"]
                label = cost_code_display_aliases(target["values"])["attributed_contract"]
                assert "Labor agreement" in label and "note-contract" not in label
                assert target["values"]["contract_ids"] == ["note-contract"]
                assert local["presentation"]["metadata"]["financial_contract"]["metrics"]["incurred_cost"] == 120
                async with repository._pool.connection() as conn:
                    rows = await (await conn.execute("select row_id,contract_ids_json from business_contract_attribution_rows "
                                                     "where row_id like 'published-1-%%' order by row_id")).fetchall()
                selected = {row["row_id"]: row["contract_ids_json"] for row in rows}
                assert "note-contract" in selected["published-1-0"]
                assert "note-contract" not in selected.get("published-1-1", "")
        finally:
            provider.close()
            await repository._pool.close()
    _run_async(scenario())


def test_note_and_amount_batch_uses_financial_path_and_updates_client(postgres_dsn):
    async def scenario():
        repository, provider, app, headers = await _start(postgres_dsn)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                body_before, before = await _snapshot(client, headers)
                # L3 pending history is inactive. Keep its API rejection in
                # this real transaction test before exercising a legal L2
                # note + amount publication.
                invalid = _command("cost_code_override", "project-1:01-01-0010:unincurred",
                                   "unincurred", "25", cost_code="01-01-0010", cost_code_level=3)
                rejected = await client.post("/mutations",
                    headers={**headers, "Idempotency-Key": invalid["client_mutation_id"]}, json=invalid)
                assert rejected.status_code == 400, rejected.text
                assert rejected.json()["code"] == "unsupported_cost_code_level", rejected.text
                unchanged, _ = await _snapshot(client, headers)
                assert unchanged["content_hash"] == body_before["content_hash"]
                batch = {"idempotency_key": uuid.uuid4().hex, "commands": [
                    _command("cost_code_override", "project-1:01-01-0000:unincurred_remark", "unincurred_remark",
                             "Mixed note", cost_code="01-01-0000", cost_code_level=2),
                    _command("cost_code_override", "project-1:01-01-0000:unincurred", "unincurred",
                             "25", cost_code="01-01-0000", cost_code_level=2)]}
                response = await client.post("/mutations/batch",
                    headers={**headers, "Idempotency-Key": batch["idempotency_key"]}, json=batch)
                assert response.status_code == 200, response.text
                jobs = response.json()["queued_jobs"]
                assert len(jobs) == 1 and jobs[0]["request_scope"]["financial_change"] is True
                await _run_jobs(repository)
                _, after = await _snapshot(client, headers)
                old = before["presentation"]["metadata"]["financial_contract"]
                new = after["presentation"]["metadata"]["financial_contract"]
                assert new["metrics"]["dynamic_cost"] == old["metrics"]["dynamic_cost"] + 25
                assert new["content_hash"] != old["content_hash"]
                assert any(row["values"].get("subject_unincurred_remark") == "Mixed note" for row in after["rows"])
        finally:
            provider.close()
            await repository._pool.close()
    _run_async(scenario())


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("view", ["project_info", "cost_summary"])
def test_profile_delta_two_normal_clients_after_real_publication(postgres_dsn, view):
    from costflow.services.profile_snapshot_delta import apply_profile_delta

    class EditorAuth:
        async def user_from_bearer(self, token):
            return UserContext(user_id=token, role="editor", project_ids=["project-1"])

    async def scenario():
        repository, provider, app, headers = await _start(postgres_dsn)
        # Current source-owner read contract has no retained DDL in the migration
        # fixture. An explicitly empty synthetic mapping exercises this scenario
        # only; it is not a production migration or an owner/RLS acceptance test.
        import os

        import psycopg
        from psycopg import sql
        async with repository._pool.connection() as conn:
            schema = (await (await conn.execute("select current_schema() as name")).fetchone())["name"]
        with psycopg.connect(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"]) as admin:
            relation = sql.Identifier(schema, "business_project_source_owners")
            admin.execute(sql.SQL("create table {}(org_id text not null, project_id text not null, "
                                  "resolved_project_id text not null)").format(relation))
            admin.execute(sql.SQL("grant select on {} to costflow_business").format(relation))
        # Keep extra independent rows so a single-row patch is actually cheaper.
        async with repository._pool.connection() as conn:
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) "
                               "select 'local','delta-peer-'||i,'Peer '||i from generate_series(1,12) i")
            await conn.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                               "select org_id,project_id,'yes' from cloud_project_master "
                               "on conflict(org_id,project_id) do update set show_in_cost_summary='yes'")
            async with conn.cursor() as cur:
                await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex,
                    "project_ids": ["project-1", *[f"delta-peer-{i}" for i in range(1,13)]]})
        from business_api.change_events import PostgresChangeEventStore
        app.state.auth_backend = EditorAuth()
        app.state.change_event_store = PostgresChangeEventStore(postgres_dsn, connection_pool=repository._pool)
        # Same ordinary identity, separate session/cache baselines as on two PCs.
        left = {**headers, "X-CostFlow-Actor-Session-Id": "delta-left"}
        right = {**headers, "X-CostFlow-Actor-Session-Id": "delta-right"}
        async def read(client, hdr, base):
            response = await client.get("/runtime/snapshots", headers=hdr,
                params={"view_key": view, "scope_key": "__org__", "profile_delta_base": base})
            assert response.status_code == 200, response.text
            return response.json()
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                bases = [await read(client, hdr, "bootstrap") for hdr in (left, right)]
                for base in bases:
                    assert "payload" in base and base["payload"]["state"] == "ready"
                await _submit(client, left, _command("project_profile", "project-1", "project_type", "SFH"))
                await _run_jobs(repository)
                for hdr, base in zip((left, right), bases, strict=True):
                    updated = await read(client, hdr, base["content_hash"])
                    if "payload_delta" not in updated:
                        print("delta fallback", view, [(old.get("row_key"), new.get("row_key"),
                            {k: (old.get("values", {}).get(k), v) for k,v in new.get("values", {}).items()
                             if old.get("values", {}).get(k) != v})
                            for old,new in zip(base["payload"]["rows"],updated["payload"]["rows"], strict=False)])
                    assert "payload_delta" in updated, (view, updated.keys(), [
                        {"row": new.get("row_key"), "changes": {k: (old.get("values", {}).get(k), v)
                         for k, v in new.get("values", {}).items() if old.get("values", {}).get(k) != v}}
                        for old, new in zip(base["payload"]["rows"], updated.get("payload", {}).get("rows", []), strict=False)])
                    merged = apply_profile_delta(base["payload"], updated["payload_delta"],
                        base_hash=base["content_hash"], target_hash=updated["content_hash"])
                    full = await read(client, hdr, "bootstrap")
                    assert merged == full["payload"]
                    assert any("SFH" in row["values"].values() for row in merged["rows"])
        finally:
            provider.close()
            await repository._pool.close()
    _run_async(scenario())
