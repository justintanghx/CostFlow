"""Prove scoped SSE gaps using committed rows in the retained PostgreSQL lane."""

import uuid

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
