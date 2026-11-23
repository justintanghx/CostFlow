"""Business-edit history runs against the retained real PostgreSQL lane."""

import asyncio
import uuid
from decimal import Decimal

import pytest

from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected, RevisionConflict
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


@pytest.mark.parametrize("initial_code", ["01-00-0000", "", "unmatched source code"])
def test_split_history_restores_automatic_inputs_and_refreshes_before_next_edit(postgres_dsn, initial_code):
    _run_async(_split_history(postgres_dsn, initial_code))


async def _split_history(dsn, initial_code="01-00-0000", scenario=None):
    from business_api.flow_leaf_projection import _manual_rows
    from business_api.split_edit_inputs import automatic_materialization

    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_project_master set project_name='History project',revision=revision+1 where project_id='project-1'")
                await cur.execute(
                    """insert into cloud_cost_code_dict(org_id,code,description,level)
                values('local','01-00-0000','General',1),('local','02-00-0000','Site',1)"""
                )
                await cur.execute(
                    """insert into source_transactions(source_key,record_key,request_no,payee,amount,flow_type,status)
                values('ramp','history-split','S001','Recipient','200','Ramp','Approved')"""
                )
                for index in range(2):
                    await cur.execute(
                        """insert into business_flow_projection_leaf_rows(
                    org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                    project_name,cost_code,recognized_project_id,recognized_project_name,
                    recognized_project_state,recognized_cost_code,recognized_cost_code_state,
                    recognized_cost_code_desc,split_amount,output_revision)
                    values('local','ramp','history-split',901,%s,0,%s,true,'Raw project','Raw code',
                    'project-1','History project','auto',%s,'auto','General',100,1)""",
                        (f"history-split-{index}", index, initial_code),
                    )

        async def edit(field, value, revision):
            body = MutationDryRunRequest(
                operation="update", entity_type="split_row", entity_id="history-split-0",
                base_revision=revision, expected_revision=revision, revision_scope="row",
                field_key=field, client_mutation_id=uuid.uuid4().hex,
                payload={"row_id": "history-split-0", "project_id": "project-1",
                         "field_key": field, "new_value": value},
            )
            return await repository.commit_mutation(
                body, user=user, impact=ImpactGraph().resolve(body.operation, body.entity_type),
                operation_id="split-history", diagnostics_id="history-test",
            )

        async def state():
            conn = await repository._pool.acquire()
            async with conn:
                async with conn.cursor() as cur:
                    await cur.execute("select * from split_rows where row_id='history-split-0'")
                    row = dict(await cur.fetchone())
                    manual, _ = await _manual_rows(cur, sources=[{"record_key": "history-split"}])
                    return row, manual

        if scenario is not None:
            return await scenario(repository, user, edit, state)
        await edit("split_amount", "150", 1)
        await edit("recognized_cost_code", "02-00-0000", 2)
        await edit("split_amount", "180", 3)
        _, edited_manual = await state()
        history = await repository.edit_history(user=user)
        assert len(history["undo"]) == 3
        assert history["undo"][0]["location"] == {
            "view_key": "flow", "entity_type": "split_row", "entity_id": "history-split-0",
            "field_key": "split_amount", "row_id": "history-split-0",
        }
        assert "History project · 流程 S001 · 拆分行 1" in history["undo"][0]["description"]["zh"]
        undone = await _move(repository, user, direction="undo", target=history["undo"][-1]["action_id"], revision=3)
        row, manual = await state()
        assert Decimal(row["split_amount"]) == 100
        assert row["recognized_cost_code"] == initial_code
        assert row["is_user_modified"] == 0
        assert not manual
        assert (row["project_name"], row["cost_code"]) == ("Raw project", "Raw code")
        redone = await _move(repository, user, direction="redo",
                             target=undone["history"]["redo"][-1]["action_id"], revision=4)
        row, manual = await state()
        assert Decimal(row["split_amount"]) == 180 and row["recognized_cost_code"] == "02-00-0000"
        assert manual == edited_manual
        # A protected leaf retains its complete topology, without promoting the
        # unchanged automatic sibling into another manual edit.
        assert [item["row_id"] for item in manual["history-split"]] == ["history-split-0", "history-split-1"]
        edited, sibling = manual["history-split"]
        assert edited["is_user_modified"] == 1
        assert automatic_materialization(sibling)
        assert Decimal(sibling["split_amount"]) == 100
        assert sibling["recognized_cost_code"] == initial_code
        assert sibling["recognized_cost_code_state"] == sibling["recognized_project_state"] == "auto"
        assert (sibling["project_name"], sibling["cost_code"]) == ("Raw project", "Raw code")
        undone = await _move(repository, user, direction="undo",
                             target=redone["history"]["undo"][-1]["action_id"], revision=5)
        row, _ = await state()
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                # A new source generation publishes a changed automatic amount.
                await cur.execute("update source_transactions set amount='240',revision=revision+1 where record_key='history-split'")
                await cur.execute(
                    "update business_flow_projection_leaf_rows set split_amount=120,output_revision=2 where record_key='history-split'"
                )
        with pytest.raises(MutationRejected, match="changed after your edit"):
            await _move(repository, user, direction="redo", target=undone["history"]["redo"][0]["action_id"], revision=6)
        await edit("recognized_cost_code", "02-00-0000", row["revision"])
        row, _ = await state()
        assert Decimal(row["split_amount"]) == 120
        assert row["recognized_cost_code"] == "02-00-0000"
        assert not (await repository.edit_history(user=user))["redo"]
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """insert into split_rows(org_id,row_id,record_id,record_key,parent_row_id,
                level,sort_order,split_amount,is_user_modified,revision,is_deleted)
                values('local','user-child',901,'history-split','history-split-1',1,2,40,1,1,0)"""
                )
                manual, _ = await _manual_rows(cur, sources=[{"record_key": "history-split"}])
                assert {item["row_id"] for item in manual["history-split"]} == {
                    "history-split-0", "history-split-1", "user-child",
                }
        history = await repository.edit_history(user=user)
        with pytest.raises(MutationRejected) as conflict:
            await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"],
                        revision=history["revision"])
        assert conflict.value.code == "edit_history_conflict"
    finally:
        await repository._pool.close()


def test_split_project_move_rechecks_both_projects_and_can_restore_unknown_project(postgres_dsn):
    async def scenario(repository, user, edit, state):
        from business_api.permissions import ACTION_EDIT_SCOPE

        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "insert into cloud_project_master(org_id,project_id,project_name) values('local','project-2','Project Two')"
                )
        await edit("recognized_project_name", "Project Two", 1)
        history = await repository.edit_history(user=user)
        assert set(history["undo"][0]["project_ids"]) == {"project-1", "project-2"}
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """insert into cloud_permission_rules(org_id,id,subject_type,subject_id,action,
                    effect,scope_type,scope_value) values('local','history-scope','user','alice',%s,'allow','project','project-1')""",
                    (ACTION_EDIT_SCOPE,),
                )
        restricted = user.model_copy(update={"role": "editor", "project_ids": ["project-1", "project-2"]})
        with pytest.raises(MutationRejected) as denied:
            await _move(repository, restricted, direction="undo", target=history["undo"][0]["action_id"], revision=1)
        assert denied.value.code == "edit_history_permission_denied"
        assert (await state())[0]["recognized_project_id"] == "project-2"
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=1)
        row, _ = await state()
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """update business_flow_projection_leaf_rows set recognized_project_id='',
                    recognized_project_name='Unknown source project',recognized_project_state='unmatched'
                    where row_id='history-split-0'"""
                )
        await edit("recognized_project_name", "Project Two", row["revision"])
        history = await repository.edit_history(user=user)
        await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        row, _ = await state()
        assert row["recognized_project_id"] == ""
        assert row["recognized_project_name"] == "Unknown source project"
        assert row["recognized_project_state"] == "unmatched"

    _run_async(_split_history(postgres_dsn, scenario=scenario))


@pytest.mark.parametrize("action", ["edit", "undo"])
def test_split_edit_and_ramp_import_share_source_before_manual_row_lock_order(postgres_dsn, action):
    async def scenario(repository, user, edit, state):
        from business_api.postgres_repository import _load_ramp_repository_rows

        await edit("split_amount", "150", 1)
        history = await repository.edit_history(user=user)
        sources_locked, release_import = asyncio.Event(), asyncio.Event()
        importer_pid = None

        async def importing():
            nonlocal importer_pid
            conn = await repository._pool.acquire()
            async with conn:
                async with conn.cursor() as cur:
                    await cur.execute("select pg_backend_pid() as pid")
                    importer_pid = (await cur.fetchone())["pid"]

                    class PausedCursor:
                        async def execute(self, query, params=None):
                            if str(query).lstrip().startswith("select row_id,record_id,record_key,parent_row_id"):
                                sources_locked.set()
                                await release_import.wait()
                            return await cur.execute(query, params)

                        async def fetchall(self):
                            return await cur.fetchall()

                    return await _load_ramp_repository_rows(PausedCursor(), lock_manual_rows=True)

        import_task = asyncio.create_task(importing())
        edit_task = None
        try:
            await asyncio.wait_for(sources_locked.wait(), 5)
            edit_task = asyncio.create_task(
                edit("split_amount", "175", 2) if action == "edit" else
                _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=1)
            )
            observer = await repository._pool.acquire()
            async with observer:
                async with observer.cursor() as cur:
                    async with asyncio.timeout(5):
                        while True:
                            if edit_task.done():
                                await edit_task
                                raise AssertionError("split edit bypassed the held source lock")
                            await cur.execute("select pg_stat_clear_snapshot()")
                            await cur.execute(
                                "select count(*) as count from pg_stat_activity where %s=any(pg_blocking_pids(pid))",
                                (importer_pid,),
                            )
                            if (await cur.fetchone())["count"]:
                                break
                            await asyncio.sleep(0.01)
            release_import.set()
            await asyncio.wait_for(import_task, 5)
            await asyncio.wait_for(edit_task, 5)
            assert Decimal((await state())[0]["split_amount"]) == (175 if action == "edit" else 100)
        finally:
            release_import.set()
            for task in (import_task, edit_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(*(task for task in (import_task, edit_task) if task is not None), return_exceptions=True)

    _run_async(_split_history(postgres_dsn, scenario=scenario))


async def _commit(repository, user, *, row="history-cost", value=None, revision=0,
                  operation="upsert", field="amount"):
    payload = {"project_id": "project-1"}
    if value is not None:
        payload.update(field_key=field, new_value=value)
    body = MutationDryRunRequest(
        operation=operation, entity_type="off_process_cost", entity_id=row,
        base_revision=revision, field_key=field if value is not None else None,
        client_mutation_id=uuid.uuid4().hex, payload=payload,
    )
    return await repository.commit_mutation(
        body, user=user, impact=ImpactGraph().resolve(operation, "off_process_cost"),
        operation_id="edit-history-test", diagnostics_id="edit-history-test",
    )


async def _seed(repository, user, row="history-cost"):
    # Fixture creation is an independent user's edit. Tests below begin at the
    # existing row; user-created rows have their own structural-history cases.
    user = user.model_copy(update={"user_id": "fixture-seed"})
    body = MutationDryRunRequest(
        operation="upsert", entity_type="off_process_cost", entity_id=row,
        client_mutation_id=uuid.uuid4().hex,
        payload={"project_id": "project-1", "row_id": row, "amount": "100",
                 "cost_item": "Material delivery", "payee": "Recipient"},
    )
    await repository.commit_mutation(
        body, user=user, impact=ImpactGraph().resolve("upsert", "off_process_cost"),
        operation_id="seed", diagnostics_id="edit-history-test",
    )


async def _row(repository, row="history-cost"):
    conn = await repository._pool.acquire()
    async with conn:
        async with conn.cursor() as cur:
            # The product edits through the business token; mirror versions may
            # advance twice when restoring a value plus its original input mode.
            await cur.execute("select c.amount,coalesce(r.revision,c.revision) as revision,c.is_deleted "
                              "from cloud_off_process_cost c left join business_revisions r "
                              "on r.entity_key='off_process_cost:'||c.id where c.id=%s", (row,))
            return dict(await cur.fetchone())


async def _move(repository, user, *, direction, target, revision, key=None):
    request = {"direction": direction, "target_action_id": target, "expected_revision": revision,
               "idempotency_key": key or uuid.uuid4().hex}
    return await repository.move_edit_history(
        request, user=user, operation_id="move-history-test", diagnostics_id="edit-history-test",
    )


def test_personal_history_persists_multistep_undo_redo_noop_and_conflict(postgres_dsn):
    _run_async(_history_roundtrip(postgres_dsn))


async def _history_roundtrip(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        alice = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        bob = alice.model_copy(update={"user_id": "bob"})
        await _seed(repository, alice)
        await _commit(repository, alice, value="150", revision=1)
        await _commit(repository, alice, value="200", revision=2)
        history = await repository.edit_history(user=alice)
        assert len(history["undo"]) == 2
        assert "150 → 200" in history["undo"][0]["description"]["zh"]
        assert not (await repository.edit_history(user=bob))["undo"]
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select scope_key,actor_id,authoritative_result from business_change_events
                where entity_type='edit_history' and actor_id='alice' order by event_sequence"""
                )
                assert [dict(row) for row in await cur.fetchall()] == [
                    {"scope_key": "__org__", "actor_id": "alice", "authoritative_result": {"revision": revision}}
                    for revision in (1, 2)
                ]
        target, key = history["undo"][-1]["action_id"], uuid.uuid4().hex
        undone = await _move(repository, alice, direction="undo", target=target, revision=2, key=key)
        assert await _row(repository) == {"amount": "100", "revision": 5, "is_deleted": 0}
        assert not undone["history"]["undo"]
        assert len(undone["history"]["redo"]) == 2
        assert len(undone["queued_jobs"]) == 1
        assert await _move(repository, alice, direction="undo", target=target, revision=2, key=key) == undone
        redone = await _move(repository, alice, direction="redo",
                             target=undone["history"]["redo"][-1]["action_id"], revision=3)
        assert await _row(repository) == {"amount": "200", "revision": 7, "is_deleted": 0}
        one_undo = await _move(repository, alice, direction="undo",
                               target=redone["history"]["undo"][0]["action_id"], revision=4)
        await _commit(repository, alice, value="150", revision=8)
        after_noop = await repository.edit_history(user=alice)
        assert after_noop == one_undo["history"]
        await _move(repository, alice, direction="redo",
                    target=after_noop["redo"][0]["action_id"], revision=5)
        assert (await _row(repository))["amount"] == "200"
        await _commit(repository, bob, value="175", revision=10)
        await _commit(repository, bob, value="200", revision=11)
        before = await repository.edit_history(user=alice)
        with pytest.raises(MutationRejected) as conflict:
            await _move(repository, alice, direction="undo", target=before["undo"][0]["action_id"], revision=6)
        assert conflict.value.code == "edit_history_conflict"
        assert (await _row(repository))["amount"] == "200"
        assert await repository.edit_history(user=alice) == before
        assert len((await repository.edit_history(user=bob))["undo"]) == 2
    finally:
        await repository._pool.close()


def test_own_mixed_fields_on_one_row_undo_and_redo_as_one_continuous_history(postgres_dsn):
    _run_async(_mixed_field_history(postgres_dsn))


async def _mixed_field_history(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        await _seed(repository, user)
        await _commit(repository, user, value="150", revision=1)
        await _commit(repository, user, value="Another recipient", field="payee", revision=2)
        await _commit(repository, user, value="200", revision=3)
        history = await repository.edit_history(user=user)
        undone = await _move(repository, user, direction="undo",
                             target=history["undo"][-1]["action_id"], revision=3)
        assert await _row(repository) == {"amount": "100", "revision": 7, "is_deleted": 0}
        redone = await _move(repository, user, direction="redo",
                             target=undone["history"]["redo"][-1]["action_id"], revision=4)
        assert len(redone["history"]["undo"]) == 3
        assert await _row(repository) == {"amount": "200", "revision": 10, "is_deleted": 0}
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select payee from cloud_off_process_cost where id='history-cost'")
                assert (await cur.fetchone())["payee"] == "Another recipient"
    finally:
        await repository._pool.close()


def test_history_second_conflict_rolls_back_first_undo_and_cursor(postgres_dsn):
    _run_async(_history_atomic_conflict(postgres_dsn))


async def _history_atomic_conflict(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        alice = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        bob = alice.model_copy(update={"user_id": "bob"})
        for row in ("history-cost", "another-cost"):
            await _seed(repository, alice, row)
            await _commit(repository, alice, row=row, value="150", revision=1)
        await _commit(repository, bob, value="200", revision=2)
        history = await repository.edit_history(user=alice)
        before = await _row(repository, "another-cost")
        with pytest.raises(MutationRejected) as conflict:
            await _move(repository, alice, direction="undo", target=history["undo"][-1]["action_id"], revision=2)
        assert conflict.value.code == "edit_history_conflict"
        assert await _row(repository, "another-cost") == before
        assert await repository.edit_history(user=alice) == history
        guest = alice.model_copy(update={"role": "guest"})
        with pytest.raises(MutationRejected) as denied:
            await _move(repository, guest, direction="undo", target=history["undo"][0]["action_id"], revision=2)
        assert denied.value.code == "edit_history_permission_denied"
        assert await _row(repository, "another-cost") == before
    finally:
        await repository._pool.close()


def test_pending_cost_undo_restores_automatic_state_instead_of_numeric_zero(postgres_dsn):
    _run_async(_pending_history(postgres_dsn))


async def _pending_history(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """insert into cloud_cost_code_dict(org_id,code,description,level)
                values('local','01-00-0000','General Requirements',1)"""
                )
        body = MutationDryRunRequest(
            operation="upsert", entity_type="cost_code_override", entity_id="project-1:01-00-0000:unincurred",
            client_mutation_id=uuid.uuid4().hex,
            payload={"project_id": "project-1", "cost_code": "01-00-0000", "cost_code_level": 1,
                     "field_key": "unincurred", "new_value": "600"},
        )
        await repository.commit_mutation(body, user=user, impact=ImpactGraph().resolve("upsert", "cost_code_override"),
                                         operation_id="pending", diagnostics_id="history-test")
        history = await repository.edit_history(user=user)
        result = await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=1)
        assert result["mutations"][0]["authoritative"]["is_deleted"] == 1
        redone = await _move(repository, user, direction="redo", target=result["history"]["redo"][0]["action_id"], revision=2)
        assert redone["mutations"][0]["authoritative"]["is_deleted"] == 0
        assert redone["mutations"][0]["authoritative"]["override_value"] == "600"
    finally:
        await repository._pool.close()


def test_history_http_api_uses_active_identity_and_rejects_foreign_action(postgres_dsn):
    _run_async(_history_http(postgres_dsn))


async def _history_http(dsn):
    import httpx

    from business_api.app import create_app
    from business_api.auth import AuthError
    from tests.test_business_api_contracts import FakeSessionChecker, _settings

    alice = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    bob = alice.model_copy(update={"user_id": "bob"})

    class Auth:
        async def user_from_bearer(self, token):
            if token not in {"alice", "bob"}:
                raise AuthError("invalid")
            return alice if token == "alice" else bob

    repository = PostgresBusinessRepository(dsn)
    try:
        await _seed(repository, alice)
        checker = FakeSessionChecker()
        app = create_app(_settings(), auth_backend=Auth(), repository=repository, session_checker=checker)
        headers = {"Authorization": "Bearer alice", "X-CostFlow-Actor-Session-Id": "alice-session",
                   "X-CostFlow-Client-Version": "2.2.6"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/edit-history", headers={"X-CostFlow-Client-Version": "2.2.6"})).status_code == 401
            command_id = uuid.uuid4().hex
            response = await client.post("/mutations", headers=headers, json={
                "operation": "upsert", "entity_type": "off_process_cost", "entity_id": "history-cost",
                "base_revision": 1, "field_key": "amount", "client_mutation_id": command_id,
                "payload": {"project_id": "project-1", "field_key": "amount", "new_value": "150"},
            })
            assert response.status_code == 200, response.text
            own = (await client.get("/edit-history", headers=headers)).json()
            other_headers = {**headers, "Authorization": "Bearer bob", "X-CostFlow-Actor-Session-Id": "bob-session"}
            other = (await client.get("/edit-history?user_id=alice", headers=other_headers)).json()
            assert not other["undo"]
            move = {"direction": "undo", "target_action_id": own["undo"][0]["action_id"],
                    "expected_revision": 0, "idempotency_key": uuid.uuid4().hex}
            denied = await client.post("/edit-history/move", headers=other_headers, json=move)
            assert denied.status_code == 409
            assert denied.json()["code"] == "edit_history_target_missing"
            assert (await client.post("/edit-history/move", headers=other_headers,
                                      json={**move, "user_id": "alice"})).status_code == 422
            own_move = {**move, "expected_revision": own["revision"]}
            first = await client.post("/edit-history/move", headers=headers, json=own_move)
            assert first.status_code == 200, first.text
            replay = await client.post("/edit-history/move",
                                       headers={**headers, "X-CostFlow-Actor-Session-Id": "alice-new-session"},
                                       json=own_move)
            assert replay.status_code == 200
            assert replay.json() == first.json()
            assert (await _row(repository))["amount"] == "100"
            checker.revoked = True
            assert (await client.get("/edit-history", headers=headers)).status_code == 401
    finally:
        await repository._pool.close()


def test_supplier_undo_restores_recognition_without_touching_other_recipients(postgres_dsn):
    _run_async(_supplier_history(postgres_dsn))


async def _supplier_history(dsn):
    repository = PostgresBusinessRepository(dsn)
    try:
        user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("update cloud_project_master set project_name='History project',revision=revision+1 where project_id='project-1'")
                for number, name in enumerate(("ABC", "DEF", "GHI"), 1):
                    await cur.execute(
                        "insert into cloud_vendor_master(org_id,vendor_id,vendor_name) values('local',%s,%s)",
                        (f"history-vendor-{number}", name),
                    )
                for record_id, name in ((1, "ABC"), (2, "GHI")):
                    await cur.execute(
                        """insert into source_transactions(source_key,record_key,request_no,payee,amount,flow_type,status)
                    values('speed_lark',%s,'001',%s,'100','Speed Lark','Approved')""",
                        (f"recipient-{record_id}", name),
                    )
                    await cur.execute(
                        """insert into business_flow_projection_leaf_rows(
                    org_id,source_key,record_key,record_id,row_id,level,sort_order,is_leaf,
                    recognized_project_id,recognized_project_name,split_amount,output_revision)
                    values('local','speed_lark',%s,%s,%s,0,0,true,'project-1','Project 1',100,1)""",
                        (f"recipient-{record_id}", record_id, f"leaf-{record_id}"),
                    )
        body = MutationDryRunRequest(
            operation="upsert", entity_type="vendor_resolution_override", entity_id="1",
            field_key="recognized_vendor_name", client_mutation_id=uuid.uuid4().hex,
            payload={"record_id": 1, "source_key": "speed_lark", "record_key": "recipient-1",
                     "project_id": "project-1", "project_ids": ["project-1"],
                     "field_key": "recognized_vendor_name", "new_value": "DEF"},
        )
        await repository.commit_mutation(body, user=user, impact=ImpactGraph().resolve(body.operation, body.entity_type),
                                         operation_id="supplier", diagnostics_id="history-test")
        history = await repository.edit_history(user=user)
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select project_name from cloud_project_master where project_id='project-1'")
                project_name = (await cur.fetchone())["project_name"]
        assert history["undo"][0]["description"]["zh"].startswith(f"{project_name} · 流程 001 · ")
        assert "ABC（自动） → DEF" in history["undo"][0]["description"]["zh"]
        undone = await _move(repository, user, direction="undo", target=history["undo"][0]["action_id"], revision=1)
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select is_deleted,is_user_modified from cell_state where record_id=1 order by \"column\"")
                assert [dict(row) for row in await cur.fetchall()] == [
                    {"is_deleted": 1, "is_user_modified": 0}, {"is_deleted": 1, "is_user_modified": 0},
                ]
        await _move(repository, user, direction="redo", target=undone["history"]["redo"][0]["action_id"], revision=2)
        conn = await repository._pool.acquire()
        async with conn:
            async with conn.cursor() as cur:
                await cur.execute("select value,is_deleted from cell_state where record_id=1 and \"column\"='recognized_vendor_name'")
                assert dict(await cur.fetchone()) == {"value": "DEF", "is_deleted": 0}
                await cur.execute("select count(*) as count from cell_state where record_id=2")
                assert (await cur.fetchone())["count"] == 0
                await cur.execute("select payee from source_transactions order by record_key")
                assert [row["payee"] for row in await cur.fetchall()] == ["ABC", "GHI"]
    finally:
        await repository._pool.close()


@pytest.mark.parametrize("entity_type", ["cost_code_override", "project_cost_override"])
def test_pending_edit_waits_for_history_move_without_reverse_lock_order(postgres_dsn, monkeypatch, entity_type):
    _run_async(_pending_concurrency(postgres_dsn, monkeypatch, entity_type))


async def _pending_concurrency(dsn, monkeypatch, entity_type):
    from business_api import edit_history_mutations as moving
    from business_api import financial_ledger_accounting as accounting

    repository = PostgresBusinessRepository(dsn)
    try:
        alice = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
        bob = alice.model_copy(update={"user_id": "bob"})
        field = "unincurred" if entity_type == "cost_code_override" else "override_pending_cost_note"
        payload = {"project_id": "project-1", "field_key": field, "new_value": "600"}
        entity_id = f"project-1:{field}"
        if entity_type == "cost_code_override":
            payload.update(cost_code="01-00-0000", cost_code_level=1)
            entity_id = "project-1:01-00-0000:unincurred"
            conn = await repository._pool.acquire()
            async with conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """insert into cloud_cost_code_dict(org_id,code,description,level)
                    values('local','01-00-0000','General Requirements',1)"""
                    )
        initial = MutationDryRunRequest(
            operation="upsert", entity_type=entity_type, entity_id=entity_id,
            client_mutation_id=uuid.uuid4().hex, payload=payload,
        )

        async def commit(body, user):
            return await repository.commit_mutation(
                body, user=user, impact=ImpactGraph().resolve("upsert", entity_type),
                operation_id="pending-concurrent", diagnostics_id="history-test",
            )

        await commit(initial, alice)
        history = await repository.edit_history(user=alice)
        move_ready, release_move, edit_ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
        original_read, original_lock = moving.read_effects, accounting.lock_accounting_mutation_scope
        pids = {}

        async def pause_move(cur, body, user, *, lock=False, recorded_effects=None):
            if user.user_id == "alice" and lock:
                move_ready.set()
                await asyncio.wait_for(release_move.wait(), timeout=5)
            return await original_read(cur, body, user, lock=lock, recorded_effects=recorded_effects)

        async def observe_edit(cur, body, user):
            if user.user_id == "bob":
                await cur.execute("select pg_backend_pid() as pid")
                pids["edit"] = (await cur.fetchone())["pid"]
                edit_ready.set()
            return await original_lock(cur, body, user)

        monkeypatch.setattr(moving, "read_effects", pause_move)
        monkeypatch.setattr(accounting, "lock_accounting_mutation_scope", observe_edit)
        move_task = asyncio.create_task(_move(repository, alice, direction="undo",
                                              target=history["undo"][0]["action_id"], revision=1))
        edit_task = None
        changed = initial.model_copy(update={
            "base_revision": 1, "client_mutation_id": uuid.uuid4().hex,
            "payload": {**payload, "new_value": "800"},
        })
        try:
            await asyncio.wait_for(move_ready.wait(), timeout=5)
            edit_task = asyncio.create_task(commit(changed, bob))
            await asyncio.wait_for(edit_ready.wait(), timeout=5)
            observer = await repository._pool.acquire()
            async with observer:
                async with observer.cursor() as cur:
                    async with asyncio.timeout(5):
                        while True:
                            await cur.execute("select cardinality(pg_blocking_pids(%s)) as waiting", (pids["edit"],))
                            if (await cur.fetchone())["waiting"]:
                                break
                            await asyncio.sleep(0.01)
            release_move.set()
            await asyncio.wait_for(move_task, timeout=5)
            with pytest.raises(RevisionConflict):
                await asyncio.wait_for(edit_task, timeout=5)
            retried = await commit(changed.model_copy(update={"base_revision": 2,
                                                             "client_mutation_id": uuid.uuid4().hex}), bob)
            assert retried.authoritative["override_value"] == "800"
            assert retried.revision == 3
            assert len((await repository.edit_history(user=alice))["redo"]) == 1
            assert len((await repository.edit_history(user=bob))["undo"]) == 1
        finally:
            release_move.set()
            for task in (move_task, edit_task):
                if task is not None and not task.done():
                    task.cancel()
            await asyncio.gather(*(task for task in (move_task, edit_task) if task is not None),
                                 return_exceptions=True)
    finally:
        await repository._pool.close()
