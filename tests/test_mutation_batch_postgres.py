"""Atomic forward edits, one personal action and exact batch retries on PostgreSQL."""

import uuid
from decimal import Decimal

import pytest

from business_api.models import MutationBatchRequest, MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected, RevisionConflict
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move, _row, _seed

postgres_dsn = _postgres_dsn


def _edit(field, value, revision=1, row="history-cost"):
    return MutationDryRunRequest(
        operation="upsert", entity_type="off_process_cost", entity_id=row,
        field_key=field, expected_revision=revision, client_mutation_id=uuid.uuid4().hex,
        payload={"project_id": "project-1", "field_key": field, "new_value": value},
    )


async def _batch(repository, user, commands):
    body = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=commands)
    return body, await repository.commit_mutation_batch(body, user=user, operation_id="batch-test", diagnostics_id="batch-test")


def test_atomic_batch_has_one_history_action_and_restores_mixed_fields(postgres_dsn):
    _run_async(_batch_roundtrip(postgres_dsn))


async def _batch_roundtrip(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _seed(repository, user)
    body, result = await _batch(repository, user, [_edit("amount", "150"), _edit("payee", "DEF"), _edit("amount", "175")])
    assert Decimal((await _row(repository))["amount"]) == Decimal("175")
    assert len(result["mutations"]) == 3
    history = result["history"]
    assert history["revision"] == 1 and len(history["undo"]) == 1
    assert history["undo"][0]["edit_count"] == 3
    target = history["undo"][0]["action_id"]
    moved = await _move(repository, user, direction="undo", target=target, revision=1)
    assert Decimal((await _row(repository))["amount"]) == Decimal("100")
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("select payee from cloud_off_process_cost where id='history-cost'")
            assert (await cur.fetchone())["payee"] == "Recipient"
    assert moved["history"]["revision"] == 2 and len(moved["history"]["redo"]) == 1
    # A later failed paste must not commit its first row or clear the redo branch.
    before = await _row(repository)
    for invalid in (_edit("amount", "not a number", before["revision"]),
                    _edit("amount", "190", before["revision"] - 1)):
        with pytest.raises((MutationRejected, RevisionConflict, ValueError)):
            await _batch(repository, user, [_edit("payee", "Must roll back", before["revision"]), invalid])
        assert await _row(repository) == before
        assert await repository.edit_history(user=user) == moved["history"]
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select payee from cloud_off_process_cost where id='history-cost'")
                assert (await cur.fetchone())["payee"] == "Recipient"
    # No-op input advances physical revisions but does not consume a history step.
    _, no_op = await _batch(repository, user, [_edit("amount", "100", before["revision"])])
    assert no_op["history"] == moved["history"]
    await _move(repository, user, direction="redo", target=target, revision=2)
    assert Decimal((await _row(repository))["amount"]) == Decimal("175")
    for command in body.commands:
        command.actor_session_id = "new-active-session"
    replay = await repository.commit_mutation_batch(body, user=user, operation_id="retry", diagnostics_id="retry")
    assert replay == result
    assert len((await repository.edit_history(user=user))["undo"]) == 1
    body.commands[0].payload["new_value"] = "999"
    with pytest.raises(MutationRejected, match="original batch"):
        await repository.commit_mutation_batch(body, user=user, operation_id="retry", diagnostics_id="retry")


def test_batch_rejects_any_unsupported_or_forbidden_child_before_writes(postgres_dsn):
    _run_async(_batch_denied(postgres_dsn))


async def _batch_denied(dsn):
    repository = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    await _seed(repository, user)
    before = await _row(repository)
    unsupported = _edit("amount", "200").model_copy(update={"entity_type": "financial_ledger"})
    with pytest.raises(MutationRejected, match="batch contract"):
        await _batch(repository, user, [_edit("amount", "150"), unsupported])
    with pytest.raises(MutationRejected):
        await _batch(repository, user.model_copy(update={"role": "guest"}), [_edit("amount", "150")])
    assert await _row(repository) == before
    assert not (await repository.edit_history(user=user))["undo"]


def test_batch_http_session_identity_and_atomic_failure(postgres_dsn):
    _run_async(_http_batch(postgres_dsn))


async def _http_batch(dsn):
    import httpx

    from business_api.app import create_app
    from business_api.auth import AuthError
    from tests.test_business_api_contracts import FakeSessionChecker, _settings

    alice = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])

    class Auth:
        async def user_from_bearer(self, token):
            if token != "alice":
                raise AuthError("invalid")
            return alice

    repository = PostgresBusinessRepository(dsn)
    await _seed(repository, alice)
    checker = FakeSessionChecker()
    app = create_app(_settings(), auth_backend=Auth(), repository=repository, session_checker=checker)
    key = uuid.uuid4().hex
    headers = {"Authorization": "Bearer alice", "X-CostFlow-Actor-Session-Id": "session",
               "X-CostFlow-Client-Version": "2.2.6", "Idempotency-Key": key}
    commands = [_edit("amount", "150"), _edit("payee", "DEF")]
    commands[0].actor_session_id = "forged-body-session"
    body = {"idempotency_key": key, "commands": [command.model_dump() for command in commands]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        unauthenticated = {name: value for name, value in headers.items() if name != "Authorization"}
        assert (await client.post("/mutations/batch", headers=unauthenticated, json=body)).status_code == 401
        assert (await client.post("/mutations/batch", headers=headers, json={**body, "user_id": "bob"})).status_code == 422
        failed = {**body, "commands": [*body["commands"], _edit("amount", "NaN").model_dump()]}
        assert (await client.post("/mutations/batch", headers=headers, json=failed)).status_code == 400
        assert (await _row(repository))["amount"] == "100"
        result = await client.post("/mutations/batch", headers=headers, json=body)
        assert result.status_code == 200, result.text
        retry = await client.post("/mutations/batch", headers={**headers, "X-CostFlow-Actor-Session-Id": "new-session"}, json=body)
        assert retry.status_code == 200 and retry.json() == result.json()
        async with repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select distinct actor_session_id from business_mutations where operation_id=%s",
                                  (result.json()["mutations"][0]["operation_id"],))
                assert [row["actor_session_id"] for row in await cur.fetchall()] == ["session"]
        checker.revoked = True
        assert (await client.post("/mutations/batch", headers=headers, json=body)).status_code == 401
