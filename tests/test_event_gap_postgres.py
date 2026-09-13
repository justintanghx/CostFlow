"""Prove scoped SSE gaps using committed rows in the retained PostgreSQL lane."""

import uuid

import pytest

from business_api.change_events import PostgresChangeEventStore
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_repository import _append_change_event
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def test_scoped_gap_proof_requires_every_intermediate_event_and_no_visible_event(postgres_dsn):
    _run_async(_check_gap(postgres_dsn))


async def _check_gap(dsn):
    store = PostgresChangeEventStore(dsn)
    sequences = []
    async with store._pool.connection() as connection:
        async with connection.cursor() as cur:
            for scope in ("project-1", "project-2", ""):
                body = MutationDryRunRequest(
                    operation="refresh", entity_type="source_metadata", entity_id="ramp",
                    client_mutation_id=uuid.uuid4().hex, payload={"project_id": scope},
                )
                sequences.append(await _append_change_event(
                    cur, body=body, user=UserContext(user_id="alice", role="super_admin"),
                    audit_id=uuid.uuid4().hex, operation_id="gap-test", diagnostics_id="gap-test",
                    revision=1, authoritative={}, content_hash="metadata",
                ))
    assert sequences[2] - sequences[0] == 2
    visible = ["project-1", "__org__"]
    assert await store.gap_is_outside_scope(after=sequences[0], before=sequences[2], scope_keys=visible)
    assert not await store.gap_is_outside_scope(
        after=sequences[0], before=sequences[2], scope_keys=[*visible, "project-2"],
    )
    async with store._pool.connection() as connection:
        async with connection.cursor() as cur:
            # A sequence allocation without a row is the same evidence boundary
            # as rolled-back writes or an expired retained event.
            await cur.execute("select nextval(pg_get_serial_sequence('business_change_events','event_sequence')) as value")
            hole = int((await cur.fetchone())["value"])
    assert not await store.gap_is_outside_scope(after=hole - 1, before=hole + 1, scope_keys=visible)
    assert not await store.gap_is_outside_scope(after=0, before=1002, scope_keys=visible)
    await store._pool.close()


def test_later_commit_with_lower_source_sequence_reaches_both_clients(postgres_dsn, monkeypatch):
    _run_async(_commit_order(postgres_dsn, monkeypatch))


def test_delivery_persists_project_predecessors_and_migration_floor(postgres_dsn):
    from business_api.event_delivery import publish_event_batch

    async def scenario():
        store = PostgresChangeEventStore(postgres_dsn)
        try:
            async with store._pool.connection() as conn:
                await conn.execute("update business_event_delivery_counter set last_sequence=100,scope_history_floor=100 where org_id='local'")

            async def append(scopes):
                async with store._pool.connection() as conn:
                    async with conn.cursor() as cur:
                        for scope in scopes:
                            await _append_change_event(cur, body=MutationDryRunRequest(operation="refresh",
                                entity_type="source_metadata", entity_id="ramp", client_mutation_id=uuid.uuid4().hex),
                                user=UserContext(user_id="editor", role="super_admin"), audit_id=uuid.uuid4().hex,
                                operation_id=uuid.uuid4().hex, diagnostics_id="scope-delivery", revision=1,
                                authoritative={}, content_hash="metadata", scope_key=scope)

            await append(["project-1", "project-2", "project-1", "__org__", "project-1", "project-2"])
            assert await publish_event_batch(store._pool) == 6
            async with store._pool.connection() as conn:
                rows = await (await conn.execute("select delivery_sequence,previous_scope_sequence from business_change_events "
                                                "order by delivery_sequence")).fetchall()
                assert [(row["delivery_sequence"], row["previous_scope_sequence"]) for row in rows] == [
                    (101, 100), (102, 100), (103, 101), (104, 100), (105, 104), (106, 104)]
            await append(["project-1"])
            assert await publish_event_batch(store._pool) == 1
            async with store._pool.connection() as conn:
                latest = await (await conn.execute("select previous_scope_sequence from business_change_events where delivery_sequence=107")).fetchone()
                assert latest["previous_scope_sequence"] == 105  # Project 2 did not advance this project's base.
                heads = await (await conn.execute("select scope_key,delivery_sequence from business_event_scope_heads where org_id='local'")).fetchall()
                assert {row["scope_key"]: row["delivery_sequence"] for row in heads} == {"project-1": 107, "project-2": 106, "__org__": 104}
                # A rolled-back old server can advance delivery without writing
                # scope heads. Fence that unbound history on the next new delivery.
                await conn.execute("update business_event_delivery_counter set last_sequence=120 where org_id='local'")
            await append(["project-2"])
            assert await publish_event_batch(store._pool) == 1
            async with store._pool.connection() as conn:
                row = await (await conn.execute("select previous_scope_sequence from business_change_events where delivery_sequence=121")).fetchone()
                assert row["previous_scope_sequence"] == 120
                floor = await (await conn.execute("select scope_history_floor from business_event_delivery_counter where org_id='local'")).fetchone()
                assert floor["scope_history_floor"] == 120
            assert await publish_event_batch(store._pool) == 0
        finally:
            await store._pool.close()

    _run_async(scenario())


def test_partial_delivery_keeps_the_final_multiscope_mutation_receipt(postgres_dsn, monkeypatch):
    from business_api import event_delivery
    from business_api.impact import ImpactGraph
    from business_api.postgres_repository import (
        PostgresBusinessRepository,
        _event_sequence_for_audit,
    )

    async def check():
        repository = PostgresBusinessRepository(postgres_dsn)
        user = UserContext(user_id="editor", role="super_admin")
        body = MutationDryRunRequest(operation="upsert", entity_type="project_profile", entity_id="project-1",
            expected_revision=0, client_mutation_id=uuid.uuid4().hex,
            payload={"field_key": "latest_progress", "new_value": "Framing"})
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                original = await repository._commit_mutation_in_transaction(
                    cur, body, user=user, impact=ImpactGraph().resolve(body.operation, body.entity_type),
                    operation_id="multi-scope", diagnostics_id="multi-scope")
                # A cross-project mutation adds a second notification to the
                # same immutable audit before committing either scope.
                final_source = await _append_change_event(
                    cur, body=body, user=user, audit_id=original.audit_id,
                    operation_id=original.operation_id, diagnostics_id=original.diagnostics_id,
                    revision=original.revision, authoritative=original.authoritative,
                    content_hash=original.content_hash, scope_key="project-2")
        monkeypatch.setattr(event_delivery, "DELIVERY_BATCH_SIZE", 1)
        assert await event_delivery.publish_event_batch(repository._pool) == 1
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                assert await _event_sequence_for_audit(cur, original.audit_id) == final_source
        result = await repository.commit_mutation(
            body, user=user, impact=ImpactGraph().resolve(body.operation, body.entity_type),
            operation_id="multi-scope", diagnostics_id="multi-scope")
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select delivery_sequence from business_change_events where event_sequence=%s", (final_source,))
                assert result.event_sequence == (await cur.fetchone())["delivery_sequence"]
                await cur.execute("select receipt.scope_key,receipt.previous_scope_sequence,event.previous_scope_sequence as expected "
                                  "from business_mutation_event_receipts receipt join business_change_events event using(event_sequence) "
                                  "where event.event_sequence=%s", (final_source,))
                retained = await cur.fetchone()
                assert retained["scope_key"] == "project-2"
                assert retained["previous_scope_sequence"] == retained["expected"] == 0
        assert {event.scope_key for event in result.scope_events} == {"project-1", "project-2"}
        assert max(event.event_sequence for event in result.scope_events) == result.event_sequence
        store = PostgresChangeEventStore(postgres_dsn, connection_pool=repository._pool)
        for receipt in result.scope_events:
            page = await store.list_events(scope_key=receipt.scope_key)
            event, = [event for event in page.items if event.audit_id == original.audit_id]
            assert event.event_sequence == receipt.event_sequence
            assert event.previous_scope_sequence == receipt.previous_scope_sequence
        await repository._pool.close()

    _run_async(check())


@pytest.mark.parametrize("postgres_dsn", ["070"], indirect=True)
def test_delivery_migration_keeps_legacy_cursors_and_is_safe_to_reapply(postgres_dsn):
    import os
    import re
    from pathlib import Path

    from psycopg import Connection, conninfo
    from psycopg.errors import InsufficientPrivilege

    from business_api.event_delivery import publish_event_batch

    with Connection.connect(postgres_dsn) as runtime:
        schema = runtime.execute("select current_schema()").fetchone()[0]
    assert re.fullmatch(r"costflow_lane_a_[a-f0-9]+", schema), "requires the disposable PostgreSQL fixture schema"
    admin_dsn = conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=f"-c search_path={schema}")
    migration = (Path(__file__).resolve().parents[1] / "business_api/sql/050_committed_event_delivery.sql").read_text()
    migration = migration.replace("public.", f'"{schema}".')
    insert = """insert into business_change_events(event_id,scope_key,audit_id,operation_id,diagnostics_id,
      operation,entity_type,revision_scope,revision,actor_id,content_hash)
      values(%s,'project-1','legacy','legacy','legacy','refresh','source_metadata','row',1,'legacy','legacy')
      returning event_sequence"""
    with Connection.connect(admin_dsn) as admin:
        # Simulate retained pre-upgrade events in this test-owned schema only.
        admin.execute("select nextval(pg_get_serial_sequence('business_change_events','event_sequence'))")
        legacy = admin.execute(insert, ("legacy-event",)).fetchone()[0]
        admin.execute("delete from business_event_delivery_counter")
        admin.execute("revoke update on business_change_events from costflow_business")
        admin.execute(migration)
        assert admin.execute("select delivery_sequence from business_change_events").fetchone()[0] == legacy
    with Connection.connect(postgres_dsn) as runtime:
        runtime.execute("select nextval(pg_get_serial_sequence('business_change_events','event_sequence'))")
        pending = runtime.execute(insert, ("new-event",)).fetchone()[0]
    with Connection.connect(admin_dsn) as admin:
        admin.execute(migration)
        assert admin.execute("select delivery_sequence from business_change_events where event_id='new-event'").fetchone()[0] is None
        scope_migration = (Path(__file__).resolve().parents[1] / "business_api/sql/071_event_scope_predecessors.sql").read_text()
        admin.execute(scope_migration.replace("public.", f'"{schema}".'))
        assert admin.execute("select scope_history_floor from business_event_delivery_counter").fetchone()[0] == legacy
        assert admin.execute("select previous_scope_sequence from business_change_events where event_id='legacy-event'").fetchone()[0] is None

    async def deliver():
        store = PostgresChangeEventStore(postgres_dsn)
        assert await publish_event_batch(store._pool) == 1
        page = await store.list_events(scope_key="project-1", after_event_id=legacy)
        assert page.items[0].event_id == "new-event"
        assert page.last_event_id == legacy + 1 < pending
        await store._pool.close()

    _run_async(deliver())
    with pytest.raises(InsufficientPrivilege), Connection.connect(postgres_dsn) as runtime:
        runtime.execute("update business_change_events set actor_id='tampered'")


async def _commit_order(dsn, monkeypatch):
    from business_api import event_delivery
    from business_api.event_delivery import publish_event_batch
    from business_api.impact import ImpactGraph
    from business_api.models import MutationBatchRequest
    from business_api.postgres_repository import PostgresBusinessRepository
    from tests.test_edit_history_postgres import _move

    first_client, second_client = PostgresChangeEventStore(dsn), PostgresChangeEventStore(dsn)

    async def append(cur, name):
        return await _append_change_event(cur, body=MutationDryRunRequest(
            operation="refresh", entity_type="source_metadata", entity_id="ramp", client_mutation_id=uuid.uuid4().hex,
            payload={"project_id": "project-1"}), user=UserContext(user_id=name, role="super_admin"),
            audit_id=uuid.uuid4().hex, operation_id=name, diagnostics_id="delivery-test",
            revision=1, authoritative={"actor": name}, content_hash="metadata")

    async with first_client._pool.connection() as slow:
        async with slow.cursor() as cur:
            first_source = await append(cur, "slow")
        async with second_client._pool.connection() as fast:
            async with fast.cursor() as cur:
                second_source = await append(cur, "fast")
        page = await first_client.list_events(scope_key="project-1")
        assert [item.actor_id for item in page.items] == ["fast"]
        assert first_source < second_source
        assert page.items[0].event_sequence < second_source
        # Concurrent delivery readers cannot block the still-open writer.
        assert await second_client.latest_event_sequence(scope_key="project-1") == page.last_event_id
    late = await first_client.list_events(scope_key="project-1", after_event_id=page.last_event_id)
    assert [item.actor_id for item in late.items] == ["slow"]
    assert late.last_event_id > page.last_event_id
    replay = await second_client.list_events(scope_key="project-1")
    assert [item.event_id for item in replay.items] == [page.items[0].event_id, late.items[0].event_id]

    # Rollback never consumes a delivery cursor, and readers do not rewrite
    # immutable source allocation/audit facts when they deliver an event.
    with pytest.raises(RuntimeError):
        async with first_client._pool.connection() as conn:
            async with conn.cursor() as cur:
                await append(cur, "rollback")
                raise RuntimeError("rollback source transaction")
    assert await publish_event_batch(first_client._pool) == 0
    assert await first_client.latest_event_sequence(scope_key="project-1") == late.last_event_id
    async with first_client._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select event_sequence,delivery_sequence,actor_id from business_change_events order by event_sequence")
            assert [dict(row) for row in await cur.fetchall()] == [
                {"event_sequence": first_source, "delivery_sequence": late.last_event_id, "actor_id": "slow"},
                {"event_sequence": second_source, "delivery_sequence": page.last_event_id, "actor_id": "fast"}]
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="editor", role="super_admin")
    body = MutationDryRunRequest(operation="upsert", entity_type="project_profile", entity_id="project-1",
        expected_revision=0, client_mutation_id=uuid.uuid4().hex,
        payload={"field_key": "latest_progress", "new_value": "Framing"})
    arguments = {"user": user, "impact": ImpactGraph().resolve("upsert", "project_profile"),
                 "operation_id": "delivery-receipt", "diagnostics_id": "delivery-test"}
    concurrent_publications = []

    async def other_publisher_wins(pool):
        concurrent_publications.append(await publish_event_batch(second_client._pool))
        assert await publish_event_batch(pool) == 0
        return 0

    monkeypatch.setattr(event_delivery, "publish_event_batch", other_publisher_wins)
    result = await repository.commit_mutation(body, **arguments)
    assert concurrent_publications and concurrent_publications[0] > 0
    monkeypatch.setattr(event_delivery, "publish_event_batch", publish_event_batch)
    assert await repository.commit_mutation(body, **arguments) == result
    batch = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[MutationDryRunRequest(
        operation="upsert", entity_type="project_profile", entity_id="project-1", expected_revision=result.revision,
        client_mutation_id=uuid.uuid4().hex, payload={"field_key": field, "new_value": value})
        for field, value in (("latest_progress", "Roofing"), ("cost_owner", "Team"))])
    batch_result = await repository.commit_mutation_batch(batch, user=user, operation_id="delivery-batch", diagnostics_id="delivery-test")
    move_arguments = {"direction": "undo", "target": batch_result["history"]["undo"][0]["action_id"],
                      "revision": batch_result["history"]["revision"], "key": uuid.uuid4().hex}
    moved = await _move(repository, user, **move_arguments)
    receipts = [result.model_dump(), *batch_result["mutations"], *moved["mutations"]]
    async with first_client._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select audit_id,max(event_sequence) as source,max(delivery_sequence) as delivered "
                              "from business_change_events where audit_id=any(%s) group by audit_id",
                              ([item["audit_id"] for item in receipts],))
            cursors = {row["audit_id"]: row for row in await cur.fetchall()}
    assert all(item["event_sequence"] == cursors[item["audit_id"]]["delivered"]
               and item["event_sequence"] != cursors[item["audit_id"]]["source"] for item in receipts)

    # Notification retention cannot turn a saved operation into an endless
    # retry. Expire only this disposable fixture's notification payloads.
    import os
    import re

    from psycopg import AsyncConnection, conninfo

    async with first_client._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select current_schema() as name")
            schema = (await cur.fetchone())["name"]
            await cur.execute("select count(*) as count from business_mutations")
            before = (await cur.fetchone())["count"]
    assert re.fullmatch(r"costflow_lane_a_[a-f0-9]+", schema)
    admin_dsn = conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=f"-c search_path={schema}")
    async with await AsyncConnection.connect(admin_dsn) as admin:
        await admin.execute("delete from business_change_events")
    assert await repository.commit_mutation(body, **arguments) == result
    assert await repository.commit_mutation_batch(
        batch, user=user, operation_id="delivery-batch", diagnostics_id="delivery-test") == batch_result
    assert await _move(repository, user, **move_arguments) == moved
    async with first_client._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select count(*) as count from business_mutations")
            assert (await cur.fetchone())["count"] == before
            await cur.execute("select count(*) as count from business_change_events")
            assert (await cur.fetchone())["count"] == 0
            await cur.execute("select latest_progress,cost_owner from cloud_project_profile where project_id='project-1'")
            assert dict(await cur.fetchone()) == {"latest_progress": "Framing", "cost_owner": None}
    await repository._pool.close()
    await first_client._pool.close()
    await second_client._pool.close()
