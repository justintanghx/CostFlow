from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from fastapi import HTTPException
from test_business_api_postgres_roundtrip import _run_async
from test_business_api_postgres_roundtrip import (
    postgres_dsn as shared_postgres_dsn,  # noqa: F401
)

from business_api.app import _require_project_access
from business_api.financial_authority import FinancialInputs, calculate_financial_facts
from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from costflow.services.off_process_cost import payment_id_for


def _body(
    operation: str,
    entity_type: str,
    entity_id: str,
    *,
    base_revision: int,
    payload: dict[str, object],
    request_key: str,
) -> MutationDryRunRequest:
    return MutationDryRunRequest(
        operation=operation,
        entity_type=entity_type,
        entity_id=entity_id,
        base_revision=base_revision,
        payload=payload,
        client_mutation_id=request_key,
        idempotency_key=request_key,
    )


async def _commit(
    repository: PostgresBusinessRepository,
    body: MutationDryRunRequest,
    user: UserContext,
):
    return await repository.commit_mutation(
        body,
        user=user,
        impact=ImpactGraph().resolve(body.operation, body.entity_type),
        operation_id=f"op-{body.client_mutation_id}",
        diagnostics_id=f"diag-{body.client_mutation_id}",
    )


def test_real_postgres_off_process_financial_authority_roundtrip(
    shared_postgres_dsn: str,  # noqa: F811
) -> None:
    _run_async(_assert_real_postgres_off_process_financial_authority(shared_postgres_dsn))


async def _assert_real_postgres_off_process_financial_authority(dsn: str) -> None:
    from psycopg import AsyncConnection, errors
    from psycopg.rows import dict_row

    repository = PostgresBusinessRepository(dsn)
    try:
        token = uuid.uuid4().hex
        allowed = UserContext(
            user_id=f"editor-allowed-{token}",
            role="editor",
            display_name="Allowed editor",
            project_ids=["project-1"],
        )
        denied = UserContext(
            user_id=f"editor-denied-{token}",
            role="editor",
            display_name="Denied editor",
            project_ids=["project-other"],
        )

        async def create_parent(name: str, amount: str):
            row_id = f"pg-off-process-{name}-{token}"
            body = _body(
                "upsert",
                "off_process_cost",
                row_id,
                base_revision=0,
                payload={
                    "row_id": row_id,
                    "project_id": "project-1",
                    "project_name": "Financial fixture",
                    "cost_code": "01-100",
                    "amount": amount,
                    "cost_item": "Permit",
                    "include_in_dynamic": "yes",
                },
                request_key=f"parent-{name}-{token}",
            )
            return body, await _commit(repository, body, allowed)

        async def create_payment(
            parent_id: str,
            identity: str,
            amount: str,
            paid_at: str,
        ):
            payment_id = payment_id_for(parent_id, identity)
            body = _body(
                "upsert",
                "off_process_payment",
                payment_id,
                base_revision=0,
                payload={
                    "off_process_cost_id": parent_id,
                    "idempotency_key": identity,
                    "amount": amount,
                    "paid_at": paid_at,
                    "payee": "Authority fixture",
                },
                request_key=f"create-{identity}-{token}",
            )
            return body, await _commit(repository, body, allowed)

        simple_parent_body, simple_parent = await create_parent("simple", "5000")
        simple_parent_id = str(simple_parent.authoritative["off_process_cost_id"])
        child_one_body, child_one = await create_payment(
            simple_parent_id,
            f"simple-one-{token}",
            "1200",
            "2026-07-15",
        )
        _, child_two = await create_payment(
            simple_parent_id,
            f"simple-two-{token}",
            "800",
            "2026-07-16",
        )

        assert child_one.revision == 1
        assert child_one.authoritative["payment_id"] == child_one_body.entity_id
        assert child_one.event_sequence is not None
        assert child_one.content_hash
        assert await _commit(repository, child_one_body, allowed) == child_one

        denied_body = _body(
            "upsert",
            "off_process_cost",
            f"pg-off-process-denied-{token}",
            base_revision=0,
            payload={
                "row_id": f"pg-off-process-denied-{token}",
                "project_id": "project-1",
                "amount": "1",
                "include_in_dynamic": "yes",
            },
            request_key=f"denied-{token}",
        )
        with pytest.raises(HTTPException) as denied_exc:
            _require_project_access(
                [str(denied_body.payload["project_id"])],
                denied,
            )
        assert denied_exc.value.status_code == 403
        assert denied_exc.value.detail["code"] == "project_access_denied"

        complex_parent_body, complex_parent = await create_parent("complex", "3000")
        complex_parent_id = str(complex_parent.authoritative["off_process_cost_id"])
        await create_payment(complex_parent_id, f"complex-one-{token}", "1000", "2026-07-17")
        await create_payment(complex_parent_id, f"complex-two-{token}", "500", "2026-07-18")

        async with await AsyncConnection.connect(dsn, row_factory=dict_row) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """select count(*) as row_count
                   from cloud_off_process_cost
                   where id=%s""",
                    (denied_body.entity_id,),
                )
                assert int((await cur.fetchone())["row_count"]) == 0

                await cur.execute(
                    """select parent.amount,
                          array_agg(payment.amount order by payment.paid_at) as payments
                   from cloud_off_process_cost parent
                   join cloud_off_process_payments payment
                     on payment.off_process_cost_id=parent.off_process_cost_id
                    and coalesce(payment.is_deleted,0)=0
                   where parent.org_id='local' and parent.off_process_cost_id=%s
                   group by parent.amount""",
                    (simple_parent_id,),
                )
                simple_row = dict(await cur.fetchone())
                simple = calculate_financial_facts(
                    FinancialInputs(
                        budget=Decimal("10000"),
                        off_process_expenses=(Decimal(str(simple_row["amount"])),),
                        off_process_payments=tuple(
                            Decimal(str(value)) for value in simple_row["payments"]
                        ),
                    )
                )
                assert simple == calculate_financial_facts(
                    FinancialInputs(
                        budget=Decimal("10000"),
                        off_process_expenses=(Decimal("5000"),),
                        off_process_payments=(Decimal("1200"), Decimal("800")),
                    )
                )
                assert (
                    simple.incurred,
                    simple.paid,
                    simple.pending,
                    simple.dynamic,
                    simple.remaining,
                ) == (
                    Decimal("5000"),
                    Decimal("2000"),
                    Decimal("5000"),
                    Decimal("10000"),
                    Decimal("8000"),
                )

                await cur.execute(
                    """select parent.amount,
                          array_agg(payment.amount order by payment.paid_at) as payments
                   from cloud_off_process_cost parent
                   join cloud_off_process_payments payment
                     on payment.off_process_cost_id=parent.off_process_cost_id
                    and coalesce(payment.is_deleted,0)=0
                   where parent.org_id='local' and parent.off_process_cost_id=%s
                   group by parent.amount""",
                    (complex_parent_id,),
                )
                complex_row = dict(await cur.fetchone())
                complex_facts = calculate_financial_facts(
                    FinancialInputs(
                        budget=Decimal("20000"),
                        contract_commitments=(Decimal("8000"), Decimal("4000")),
                        attributed_contract_payments=(Decimal("6000"), Decimal("5000")),
                        noncontract_payments=(Decimal("1500"),),
                        off_process_expenses=(Decimal(str(complex_row["amount"])),),
                        off_process_payments=tuple(
                            Decimal(str(value)) for value in complex_row["payments"]
                        ),
                    )
                )
                assert (
                    complex_facts.incurred,
                    complex_facts.paid,
                    complex_facts.pending,
                    complex_facts.dynamic,
                    complex_facts.remaining,
                ) == (
                    Decimal("17500"),
                    Decimal("14000"),
                    Decimal("2500"),
                    Decimal("20000"),
                    Decimal("6000"),
                )

                await cur.execute(
                    """select entity_type,revision,authoritative_result
                   from business_mutations where audit_id=%s""",
                    (child_one.audit_id,),
                )
                audit = dict(await cur.fetchone())
                assert audit["entity_type"] == "off_process_payment"
                assert audit["revision"] == 1
                assert audit["authoritative_result"] == child_one.authoritative
                await cur.execute(
                    "select event_sequence,content_hash from business_change_events where audit_id=%s",
                    (child_one.audit_id,),
                )
                event = dict(await cur.fetchone())
                assert event["event_sequence"] == child_one.event_sequence
                assert event["content_hash"] == child_one.content_hash

                await cur.execute("savepoint child_rls_guard")
                with pytest.raises(errors.InsufficientPrivilege):
                    await cur.execute(
                        """insert into cloud_off_process_payments(
                         payment_id,org_id,off_process_cost_id,amount,idempotency_key
                       ) values(%s,'other',%s,1,%s)""",
                        (str(uuid.uuid4()), simple_parent_id, f"other-{token}"),
                    )
                await cur.execute("rollback to savepoint child_rls_guard")

        update_child = _body(
            "upsert",
            "off_process_payment",
            str(child_one.authoritative["payment_id"]),
            base_revision=1,
            payload={
                "off_process_cost_id": simple_parent_id,
                "idempotency_key": f"simple-one-{token}",
                "amount": "1300",
                "paid_at": "2026-07-15",
                "payee": "Authority fixture",
            },
            request_key=f"update-child-{token}",
        )
        updated_child = await _commit(repository, update_child, allowed)
        assert updated_child.revision == 2
        assert updated_child.authoritative["amount"] == "1300"

        delete_child = _body(
            "delete",
            "off_process_payment",
            str(child_one.authoritative["payment_id"]),
            base_revision=2,
            payload={},
            request_key=f"delete-child-{token}",
        )
        deleted_child = await _commit(repository, delete_child, allowed)
        assert deleted_child.revision == 3
        assert int(deleted_child.authoritative["is_deleted"]) == 1
        restore_child = _body(
            "restore",
            "off_process_payment",
            str(child_one.authoritative["payment_id"]),
            base_revision=3,
            payload={},
            request_key=f"restore-child-{token}",
        )
        restored_child = await _commit(repository, restore_child, allowed)
        assert restored_child.revision == 4
        assert int(restored_child.authoritative["is_deleted"]) == 0

        delete_parent = _body(
            "delete",
            "off_process_cost",
            str(simple_parent_body.entity_id),
            base_revision=1,
            payload={"row_id": simple_parent_body.entity_id, "project_id": "project-1"},
            request_key=f"delete-parent-{token}",
        )
        deleted_parent = await _commit(repository, delete_parent, allowed)
        assert deleted_parent.revision == 2
        assert int(deleted_parent.authoritative["is_deleted"]) == 1
        restore_parent = _body(
            "restore",
            "off_process_cost",
            str(simple_parent_body.entity_id),
            base_revision=2,
            payload={"row_id": simple_parent_body.entity_id, "project_id": "project-1"},
            request_key=f"restore-parent-{token}",
        )
        restored_parent = await _commit(repository, restore_parent, allowed)
        assert restored_parent.revision == 3
        assert int(restored_parent.authoritative["is_deleted"]) == 0
    finally:
        await repository._pool.close()
