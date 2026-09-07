"""User-created costs and payments keep one reversible, guarded edit timeline."""

import uuid
from decimal import Decimal

import pytest
from psycopg.errors import InvalidDatetimeFormat

from business_api.impact import ImpactGraph
from business_api.models import MutationBatchRequest, MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import MutationRejected
from costflow.services.off_process_cost import payment_id_for
from costflow.services.off_process_payment_edit import payment_actions
from tests.test_business_api_postgres_roundtrip import _run_async
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_edit_history_postgres import _move

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)


def test_payment_dialog_batch_is_one_atomic_reversible_step(postgres_dsn):
    _run_async(_dialog_batch(postgres_dsn))


async def _dialog_batch(dsn):
    repo = PostgresBusinessRepository(dsn)
    alice = UserContext(user_id="alice", role="super_admin")
    try:
        cost = await _commit(repo, alice.model_copy(update={"user_id": "fixture"}), "off_process_cost", "cost",
                             {"project_id": "project-1", "amount": "100", "payee": "Acme"})
        parent = cost.authoritative["off_process_cost_id"]
        actions = payment_actions(parent, "offproc-cost", [{"amount": "30", "payee": "Acme"}, {"amount": "-5", "payee": "Acme"}])
        body = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[MutationDryRunRequest(
            operation=action["operation"], entity_type=action["entity_type"], entity_id=action["entity_id"],
            payload=action["payload"], expected_revision=0, client_mutation_id=uuid.uuid4().hex) for action in actions])
        result = await repo.commit_mutation_batch(body, user=alice, operation_id="dialog-batch", diagnostics_id="dialog-batch")
        history = result["history"]
        assert len(history["undo"]) == 1 and history["undo"][0]["edit_count"] == 2
        assert sum(row["amount"] for row in await _read(repo, "select amount from cloud_off_process_payments")) == 25
        for _ in range(2):
            history = (await _move(repo, alice, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"]))["history"]
            assert all(row["is_deleted"] == 1 for row in await _read(repo, "select is_deleted from cloud_off_process_payments"))
            history = (await _move(repo, alice, direction="redo", target=history["redo"][0]["action_id"], revision=history["revision"]))["history"]
            rows = await _read(repo, "select payment_id,amount,is_deleted from cloud_off_process_payments")
            assert {str(row["payment_id"]) for row in rows} == {action["entity_id"] for action in actions}
            assert all(row["is_deleted"] == 0 for row in rows) and sum(row["amount"] for row in rows) == 25
        assert await repo.commit_mutation_batch(body, user=alice, operation_id="retry", diagnostics_id="retry") == result
        before = await _read(repo, "select * from cloud_off_process_payments order by payment_id")
        failed_actions = payment_actions(parent, "offproc-cost", [{"amount": "10"}, {"amount": "20", "paid_at": "invalid-date"}])
        failed = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[MutationDryRunRequest(
            operation="upsert", entity_type="off_process_payment", entity_id=action["entity_id"], payload=action["payload"],
            expected_revision=0, client_mutation_id=uuid.uuid4().hex) for action in failed_actions])
        with pytest.raises(InvalidDatetimeFormat):
            await repo.commit_mutation_batch(failed, user=alice, operation_id="invalid-dialog", diagnostics_id="invalid-dialog")
        assert await _read(repo, "select * from cloud_off_process_payments order by payment_id") == before
        assert await repo.edit_history(user=alice) == history
    finally:
        await repo._pool.close()


@pytest.mark.parametrize("kind", ["off_process_cost", "off_process_payment"])
def test_net_unchanged_payment_or_parent_batch_keeps_existing_history_usable(postgres_dsn, kind):
    _run_async(_no_change_batch(postgres_dsn, kind))


async def _no_change_batch(dsn, kind):
    repo = PostgresBusinessRepository(dsn)
    alice = UserContext(user_id="alice", role="super_admin")
    try:
        cost = await _commit(repo, alice, "off_process_cost", "cost", {"project_id": "project-1", "amount": "100"})
        parent = cost.authoritative["off_process_cost_id"]
        payment_id = payment_id_for(parent, "one")
        payment = {"off_process_cost_id": parent, "idempotency_key": "one", "amount": "30"}
        await _commit(repo, alice, "off_process_payment", payment_id, payment)
        history = await repo.edit_history(user=alice)
        identity = "cost" if kind == "off_process_cost" else payment_id
        payloads = ([{"field_key": "amount", "new_value": value, "project_id": "project-1"} for value in ("150", "100")]
                    if kind == "off_process_cost" else [{**payment, "amount": value} for value in ("35", "30")])
        body = MutationBatchRequest(idempotency_key=uuid.uuid4().hex, commands=[MutationDryRunRequest(
            operation="upsert", entity_type=kind, entity_id=identity, payload=payload,
            expected_revision=1, client_mutation_id=uuid.uuid4().hex) for payload in payloads])
        result = await repo.commit_mutation_batch(body, user=alice, operation_id="net-no-op", diagnostics_id="net-no-op")
        assert result["history"] == history
        for _ in range(2):
            history = (await _move(repo, alice, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"]))["history"]
            assert not history["undo"] and len(history["redo"]) == 2
            history = (await _move(repo, alice, direction="redo", target=history["redo"][-1]["action_id"], revision=history["revision"]))["history"]
            assert len(history["undo"]) == 2 and not history["redo"]
            assert (await _read(repo, "select amount from cloud_off_process_cost where id='cost'"))[0]["amount"] == "100"
            assert (await _read(repo, "select amount from cloud_off_process_payments"))[0]["amount"] == 30
    finally:
        await repo._pool.close()


async def _commit(repo, user, kind, identity, payload, revision=0, operation="upsert"):
    body = MutationDryRunRequest(operation=operation, entity_type=kind, entity_id=identity,
        payload=payload, base_revision=revision, client_mutation_id=uuid.uuid4().hex)
    return await repo.commit_mutation(body, user=user, impact=ImpactGraph().resolve(operation, kind),
                                      operation_id="off-process-history", diagnostics_id="off-process-history")


async def _read(repo, sql, params=()):
    async with repo._pool.connection() as conn:
        return [dict(row) for row in await (await conn.execute(sql, params)).fetchall()]


def test_cost_payment_create_edit_delete_cumulative_undo_redo_repeatedly(postgres_dsn):
    _run_async(_roundtrip(postgres_dsn))


async def _roundtrip(dsn):
    repo = PostgresBusinessRepository(dsn)
    alice = UserContext(user_id="alice", role="super_admin", project_ids=["project-1"])
    bob = alice.model_copy(update={"user_id": "bob"})
    try:
        cost = await _commit(repo, alice, "off_process_cost", "cost", {
            "project_id": "project-1", "cost_item": "Delivery", "amount": "100", "payee": "Acme", "include_in_dynamic": "yes"})
        parent_id = cost.authoritative["off_process_cost_id"]
        payment_id = payment_id_for(parent_id, "payment-one")
        payment = {"off_process_cost_id": parent_id, "idempotency_key": "payment-one",
                   "amount": "30", "payee": "Acme", "paid_at": "2026-09-01"}
        await _commit(repo, alice, "off_process_payment", payment_id, payment)
        await _commit(repo, alice, "off_process_payment", payment_id, {**payment, "amount": "40"}, revision=1)
        await _commit(repo, alice, "off_process_payment", payment_id, {}, revision=2, operation="delete")
        await _commit(repo, alice, "off_process_cost", "cost", {"project_id": "project-1"}, revision=1, operation="delete")
        assert not (await repo.edit_history(user=bob))["undo"]
        for _ in range(2):
            history = await repo.edit_history(user=alice)
            assert len(history["undo"]) == 5
            assert "新增" in history["undo"][-1]["description"]["zh"]
            assert "付款 Acme" in history["undo"][1]["description"]["zh"]
            assert all(item["project_ids"] == ["project-1"] for item in history["undo"])
            undone = await _move(repo, alice, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
            assert not undone["history"]["undo"] and len(undone["history"]["redo"]) == 5
            parents = await _read(repo, "select * from cloud_off_process_cost where id='cost'")
            children = await _read(repo, "select * from cloud_off_process_payments")
            assert len(parents) == len(children) == 1 and parents[0]["is_deleted"] == children[0]["is_deleted"] == 1
            assert parents[0]["off_process_cost_id"] == children[0]["off_process_cost_id"]
            assert children[0]["payment_id"] == uuid.UUID(payment_id)
            redo = undone["history"]
            redone = await _move(repo, alice, direction="redo", target=redo["redo"][-1]["action_id"], revision=redo["revision"])
            assert len(redone["history"]["undo"]) == 5 and not redone["history"]["redo"]
            parents = await _read(repo, "select * from cloud_off_process_cost where id='cost'")
            children = await _read(repo, "select * from cloud_off_process_payments")
            assert parents[0]["is_deleted"] == children[0]["is_deleted"] == 1
            assert Decimal(children[0]["amount"]) == 40
        # Undo just the delete actions restores the live cost and latest payment.
        history = await repo.edit_history(user=alice)
        await _move(repo, alice, direction="undo", target=history["undo"][1]["action_id"], revision=history["revision"])
        assert (await _read(repo, "select is_deleted from cloud_off_process_cost where id='cost'"))[0]["is_deleted"] == 0
        assert (await _read(repo, "select is_deleted from cloud_off_process_payments"))[0]["is_deleted"] == 0
    finally:
        await repo._pool.close()


@pytest.mark.parametrize("change", ["new_payment", "parent_aba", "payment_aba"])
def test_other_users_related_changes_reject_history_without_partial_writes(postgres_dsn, change):
    _run_async(_conflict(postgres_dsn, change))


async def _conflict(dsn, change):
    repo = PostgresBusinessRepository(dsn)
    alice = UserContext(user_id="alice", role="super_admin")
    bob = alice.model_copy(update={"user_id": "bob"})
    try:
        cost = await _commit(repo, alice, "off_process_cost", "cost", {
            "project_id": "project-1", "amount": "100", "payee": "Acme"})
        parent_id = cost.authoritative["off_process_cost_id"]
        payment_id = payment_id_for(parent_id, "own")
        await _commit(repo, alice, "off_process_payment", payment_id,
            {"off_process_cost_id": parent_id, "idempotency_key": "own", "amount": "30"})
        if change == "new_payment":
            await _commit(repo, bob, "off_process_payment", payment_id_for(parent_id, "other"),
                {"off_process_cost_id": parent_id, "idempotency_key": "other", "amount": "5"})
        elif change == "parent_aba":
            for revision, value in ((1, "120"), (2, "100")):
                await _commit(repo, bob, "off_process_cost", "cost",
                    {"project_id": "project-1", "field_key": "amount", "new_value": value}, revision=revision)
        else:
            for revision, value in ((1, "35"), (2, "30")):
                await _commit(repo, bob, "off_process_payment", payment_id,
                    {"off_process_cost_id": parent_id, "idempotency_key": "own", "amount": value}, revision=revision)
        history = await repo.edit_history(user=alice)
        parents = await _read(repo, "select * from cloud_off_process_cost")
        children = await _read(repo, "select * from cloud_off_process_payments order by payment_id")
        with pytest.raises(MutationRejected) as error:
            await _move(repo, alice, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
        assert error.value.code == "edit_history_conflict"
        assert history == await repo.edit_history(user=alice)
        assert parents == await _read(repo, "select * from cloud_off_process_cost")
        assert children == await _read(repo, "select * from cloud_off_process_payments order by payment_id")
    finally:
        await repo._pool.close()


def test_payment_creation_alias_keeps_canonical_identity_through_history(postgres_dsn):
    _run_async(_alias(postgres_dsn))


async def _alias(dsn):
    repo = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    try:
        cost = await _commit(repo, user, "off_process_cost", "cost", {"project_id": "project-1", "amount": "100"})
        parent_id = cost.authoritative["off_process_cost_id"]
        payment_id = payment_id_for(parent_id, "stable")
        payment = await _commit(repo, user, "off_process_payment", "new", {
            "off_process_cost_id": parent_id, "idempotency_key": "stable", "amount": "25"})
        assert payment.entity_key == f"off_process_payment:{payment_id}"
        history = await repo.edit_history(user=user)
        undone = await _move(repo, user, direction="undo", target=history["undo"][0]["action_id"], revision=history["revision"])
        history = undone["history"]
        await _move(repo, user, direction="redo", target=history["redo"][0]["action_id"], revision=history["revision"])
        rows = await _read(repo, "select p.payment_id,p.revision as physical_revision,r.revision,p.is_deleted "
                           "from cloud_off_process_payments p join business_revisions r "
                           "on r.entity_key='off_process_payment:'||p.payment_id::text")
        assert rows == [{"payment_id": uuid.UUID(payment_id), "physical_revision": 5, "revision": 3, "is_deleted": 0}]
        await _commit(repo, user, "off_process_payment", payment_id, {
            "off_process_cost_id": parent_id, "idempotency_key": "stable", "amount": "25", "payee": "Recipient B"}, revision=3)
        latest = (await repo.edit_history(user=user))["undo"][0]
        assert "收款单位  → Recipient B" in latest["description"]["zh"]
        assert "Recipient  → Recipient B" in latest["description"]["en"]
    finally:
        await repo._pool.close()


@pytest.mark.parametrize("kind", ["off_process_cost", "off_process_payment"])
def test_own_noop_does_not_break_parent_child_history_or_add_an_edit(postgres_dsn, kind):
    _run_async(_noop(postgres_dsn, kind))


async def _noop(dsn, kind):
    repo = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    try:
        cost = await _commit(repo, user, "off_process_cost", "cost", {"project_id": "project-1", "amount": "100"})
        parent_id = cost.authoritative["off_process_cost_id"]
        payment_id = payment_id_for(parent_id, "stable")
        payload = {"off_process_cost_id": parent_id, "idempotency_key": "stable", "amount": "25"}
        await _commit(repo, user, "off_process_payment", payment_id, payload)
        before = await repo.edit_history(user=user)
        if kind == "off_process_cost":
            await _commit(repo, user, kind, "cost", {"project_id": "project-1", "field_key": "amount", "new_value": "100"}, revision=1)
        else:
            await _commit(repo, user, kind, payment_id, payload, revision=1)
        assert before == await repo.edit_history(user=user)
        undone = await _move(repo, user, direction="undo", target=before["undo"][-1]["action_id"], revision=before["revision"])
        assert not undone["history"]["undo"] and len(undone["history"]["redo"]) == 2
        await _move(repo, user, direction="redo", target=undone["history"]["redo"][-1]["action_id"], revision=undone["history"]["revision"])
        assert (await _read(repo, "select is_deleted from cloud_off_process_cost"))[0]["is_deleted"] == 0
        assert (await _read(repo, "select is_deleted from cloud_off_process_payments"))[0]["is_deleted"] == 0
    finally:
        await repo._pool.close()


def test_two_payment_creations_undo_to_parent_creation_and_redo_two_cycles(postgres_dsn):
    _run_async(_two_children(postgres_dsn))


async def _two_children(dsn):
    repo = PostgresBusinessRepository(dsn)
    user = UserContext(user_id="alice", role="super_admin")
    try:
        cost = await _commit(repo, user, "off_process_cost", "cost", {"project_id": "project-1", "amount": "100"})
        parent_id = cost.authoritative["off_process_cost_id"]
        for key, amount in (("first", "30"), ("second", "20")):
            await _commit(repo, user, "off_process_payment", payment_id_for(parent_id, key), {
                "off_process_cost_id": parent_id, "idempotency_key": key, "amount": amount})
        for _ in range(2):
            history = await repo.edit_history(user=user)
            assert len(history["undo"]) == 3
            undone = await _move(repo, user, direction="undo", target=history["undo"][-1]["action_id"], revision=history["revision"])
            assert [row["is_deleted"] for row in await _read(repo, "select is_deleted from cloud_off_process_payments")] == [1, 1]
            assert (await _read(repo, "select is_deleted from cloud_off_process_cost"))[0]["is_deleted"] == 1
            redo = undone["history"]
            await _move(repo, user, direction="redo", target=redo["redo"][-1]["action_id"], revision=redo["revision"])
            assert [row["is_deleted"] for row in await _read(repo, "select is_deleted from cloud_off_process_payments")] == [0, 0]
            assert (await _read(repo, "select is_deleted from cloud_off_process_cost"))[0]["is_deleted"] == 0
    finally:
        await repo._pool.close()
