"""Exact receipts use real runtime-role PostgreSQL and authenticated HTTP."""
import asyncio
import uuid

import httpx
import pytest

from business_api.app import create_app
from business_api.config import Settings
from business_api.models import MutationReceiptRequest
from tests.test_business_api_contracts import FakeSessionChecker
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _split_history

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


def test_exact_receipts_are_read_only_across_new_sessions_and_do_not_replay(postgres_dsn):
    async def scenario(repository, user, edit, state):
        response = await edit("recognized_cost_code", "02-00-0000", 1)
        async with repository._pool.connection() as connection:
            row = await (await connection.execute("select * from business_mutations where audit_id=%s", (response.audit_id,))).fetchone()
        command = {"operation": row["operation"], "entity_type": row["entity_type"], "entity_id": row["entity_id"],
                   "field_key": row["field_key"], "expected_revision": row["expected_revision"],
                   "revision_scope": row["revision_scope"], "payload": row["payload"],
                   "idempotency_key": row["idempotency_key"], "client_mutation_id": row["client_mutation_id"]}
        original = {"kind": "mutation_single", "idempotency_key": command["idempotency_key"], "commands": [command]}

        async def inventory():
            async with repository._pool.connection() as connection:
                counts = []
                for table in ("business_mutations", "business_change_events", "business_compute_jobs", "business_edit_history"):
                    counts.append((await (await connection.execute(f"select count(*) as n from {table}")).fetchone())["n"])
                counts.append((await (await connection.execute("select coalesce(sum(revision),0) as n from business_edit_history")).fetchone())["n"])
                return tuple(counts)

        before = await inventory()

        class Auth:
            async def user_from_bearer(self, token):
                return user if token == "alice" else user.model_copy(update={"user_id": "bob"})

        app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
            supabase_url="http://unused-auth", supabase_anon_key="synthetic"), auth_backend=Auth(),
            session_checker=FakeSessionChecker(), repository=repository)
        headers = {"Authorization": "Bearer alice", "X-CostFlow-Actor-Session-Id": "new-session-after-restart",
                   "X-CostFlow-Expected-User-Id": "alice", "X-CostFlow-Client-Version": "2.4.8"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated-receipt") as client:
            for _ in range(2):
                result = await client.post("/mutations/receipt", json=original, headers=headers)
                assert result.status_code == 200, result.text
                assert result.json() == {"state": "committed", "idempotency_key": original["idempotency_key"],
                    "confirmations": [{"idempotency_key": command["idempotency_key"],
                        "client_mutation_id": command["client_mutation_id"], "revision": "2"}]}
                assert await inventory() == before, "receipt lookup wrote audit/history/events/jobs"
            unknown = {**original, "idempotency_key": "never-sent", "commands": [dict(command,
                idempotency_key="never-sent", client_mutation_id="never-sent")]}
            result = await client.post("/mutations/receipt", json=unknown, headers=headers)
            assert result.status_code == 200 and result.json()["state"] == "unknown"
            assert await inventory() == before
            wrong_payload = {**original, "commands": [dict(command, payload={**command["payload"], "new_value": "01-00-0000"})]}
            assert (await client.post("/mutations/receipt", json=wrong_payload, headers=headers)).status_code == 409
            bob = {**headers, "Authorization": "Bearer bob", "X-CostFlow-Expected-User-Id": "bob"}
            assert (await client.post("/mutations/receipt", json=original, headers=bob)).status_code == 409
            assert await inventory() == before
            # A newer edit exists; checking the old receipt must not change it.
            later = await edit("recognized_cost_code", "01-00-0000", 2)
            after = await inventory()
            result = await client.post("/mutations/receipt", json=original, headers=headers)
            assert result.status_code == 200 and result.json()["confirmations"][0]["revision"] == "2"
            assert await inventory() == after
            current, _ = await state()
            assert current["recognized_cost_code"] == "01-00-0000" and current["revision"] == later.revision == 3

    _run_async(_split_history(postgres_dsn, scenario=scenario))


def test_batch_receipt_checks_the_exact_atomic_request_and_preserves_unknown(postgres_dsn):
    async def scenario(repository, user, edit, state):
        from business_api.models import MutationBatchRequest, MutationDryRunRequest

        async with repository._pool.connection() as connection:
            await connection.execute("insert into cloud_project_master(org_id,project_id) values('local','project-2') on conflict do nothing")

        commands = [MutationDryRunRequest(operation="upsert", entity_type="project_profile", entity_id=f"project-{index}",
            expected_revision=0, revision_scope="row", field_key="project_type",
            payload={"field_key": "project_type", "new_value": "Synthetic type"},
            idempotency_key=uuid.uuid4().hex, client_mutation_id=uuid.uuid4().hex) for index in (1, 2)]
        body = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=commands)
        committed = await repository.commit_mutation_batch(body, user=user, operation_id="synthetic-batch", diagnostics_id="synthetic-batch")
        request = MutationReceiptRequest(kind="mutation_batch", **body.model_dump())
        result = await repository.mutation_receipt(request, user=user)
        assert result["state"] == "committed" and len(result["confirmations"]) == 2
        assert [item["revision"] for item in result["confirmations"]] == [str(item["revision"]) for item in committed["mutations"]]
        unknown = request.model_copy(update={"idempotency_key": "never-sent-batch"})
        assert (await repository.mutation_receipt(unknown, user=user))["state"] == "unknown"
        other_session = request.model_copy(update={"commands": [command.model_copy(update={"actor_session_id": "new-session"}) for command in commands]})
        assert await repository.mutation_receipt(other_session, user=user) == result
        from business_api.repository import MutationRejected
        changed = request.model_copy(update={"commands": [commands[1], commands[0]]})
        with pytest.raises(MutationRejected):
            await repository.mutation_receipt(changed, user=user)

    _run_async(_split_history(postgres_dsn, scenario=scenario))


def test_independent_device_intents_keep_occ_and_only_one_same_revision_edit_commits(postgres_dsn):
    async def scenario(repository, user, edit, state):
        class Auth:
            async def user_from_bearer(self, token):
                return user

        app = create_app(Settings(api_version="0.1.0", min_client_version="2.2.0",
            supabase_url="http://unused-auth", supabase_anon_key="synthetic"), auth_backend=Auth(),
            session_checker=FakeSessionChecker(), repository=repository)
        commands = [{"operation": "update", "entity_type": "split_row", "entity_id": "history-split-0",
            "base_revision": 1, "expected_revision": 1, "revision_scope": "row", "field_key": "recognized_cost_code",
            "payload": {"row_id": "history-split-0", "project_id": "project-1",
                        "field_key": "recognized_cost_code", "new_value": code},
            "idempotency_key": uuid.uuid4().hex, "client_mutation_id": uuid.uuid4().hex}
            for code in ("01-00-0000", "02-00-0000")]
        headers = [{"Authorization": "Bearer synthetic", "X-CostFlow-Actor-Session-Id": f"device-{index}",
                    "X-CostFlow-Expected-User-Id": "alice", "X-CostFlow-Client-Version": "2.4.8",
                    "Idempotency-Key": command["idempotency_key"]} for index, command in enumerate(commands)]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated-devices") as client:
            replies = await asyncio.gather(*(client.post("/mutations", json=command, headers=header)
                for command, header in zip(commands, headers, strict=True)))
            assert sorted(reply.status_code for reply in replies) == [200, 409], [reply.text for reply in replies]
            winner = next(index for index, reply in enumerate(replies) if reply.status_code == 200)
            current, _ = await state()
            assert current["revision"] == 2
            assert current["recognized_cost_code"] == commands[winner]["payload"]["new_value"]
            for index, command in enumerate(commands):
                request = {"kind": "mutation_single", "idempotency_key": command["idempotency_key"], "commands": [command]}
                reply = await client.post("/mutations/receipt", json=request, headers=headers[index])
                assert reply.status_code == 200
                assert reply.json()["state"] == ("committed" if index == winner else "unknown")
            current_after, _ = await state()
            assert current_after == current, "confirming either result overwrote a newer value"
            async with repository._pool.connection() as connection:
                count = await (await connection.execute("select count(*) as n from business_mutations")).fetchone()
                assert count["n"] == 1, "independent local intents must not duplicate or overwrite a cloud write"

    _run_async(_split_history(postgres_dsn, scenario=scenario))
