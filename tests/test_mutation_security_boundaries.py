from __future__ import annotations

import asyncio
import inspect

import pytest

from business_api.impact import ImpactGraph
from business_api.models import (
    ImpactRule,
    MutationDryRunRequest,
    SourceImportRequest,
    UserContext,
)
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.repository import (
    InMemoryBusinessRepository,
    MutationRejected,
    _job_project_ids,
    _normalize_financial_decimal,
)
from business_api.sqlite_repository import SQLiteBusinessRepository
from costflow.db import MasterDataMirrorDAO


def _project_mutation(*, idempotency_key: str, value: str = "Alpha") -> MutationDryRunRequest:
    return MutationDryRunRequest(
        operation="upsert",
        entity_type="project_master",
        entity_id="P1",
        payload={"field_key": "project_info_project_name", "new_value": value},
        client_mutation_id=idempotency_key,
        idempotency_key=idempotency_key,
    )


def _project_impact() -> ImpactRule:
    return ImpactRule(
        operation="upsert",
        entity_type="project_master",
        direct_tables=["cloud_project_master"],
        read_models=["project_info"],
        compute_jobs=[],
        cache_scopes=["project_info"],
    )


def _cost_code_mutation(*, idempotency_key: str, value: str) -> MutationDryRunRequest:
    return MutationDryRunRequest(
        operation="upsert",
        entity_type="cost_code_override",
        entity_id="P1:01-10-0000:unincurred",
        payload={
            "project_id": "P1",
            "cost_code": "01-10-0000",
            "field_key": "unincurred",
            "cost_code_level": 2,
            "new_value": value,
        },
        client_mutation_id=idempotency_key,
        idempotency_key=idempotency_key,
    )


def test_cost_code_permission_scope_includes_canonical_entity_project() -> None:
    body = _cost_code_mutation(idempotency_key="scope", value="25").model_copy(
        update={"payload": _cost_code_mutation(idempotency_key="scope", value="25").payload | {"project_ids": ["P-ATTACKER"]}}
    )

    assert _job_project_ids(body) == ("P-ATTACKER", "P1")


def test_financial_decimal_boundary_allows_negative_and_zero_but_rejects_huge() -> None:
    assert _normalize_financial_decimal("-9,999.125") == "-9999.125"
    assert _normalize_financial_decimal("0") == "0"
    with pytest.raises(ValueError, match="two-decimal storage boundary"):
        _normalize_financial_decimal("1e100")


def test_in_memory_idempotency_key_is_bound_to_authenticated_actor() -> None:
    repository = InMemoryBusinessRepository()
    body = _project_mutation(idempotency_key="actor-bound")
    asyncio.run(
        repository.commit_mutation(
            body,
            user=UserContext(user_id="actor-a", role="admin", project_ids=["P1"]),
            impact=_project_impact(),
            operation_id="operation-a",
            diagnostics_id="diagnostics-a",
        )
    )

    with pytest.raises(MutationRejected) as rejected:
        asyncio.run(
            repository.commit_mutation(
                body,
                user=UserContext(user_id="actor-b", role="admin", project_ids=["P1"]),
                impact=_project_impact(),
                operation_id="operation-b",
                diagnostics_id="diagnostics-b",
            )
        )

    assert rejected.value.status_code == 409
    assert rejected.value.code == "idempotency_key_reused"


def test_in_memory_concurrent_duplicate_replays_one_authoritative_mutation() -> None:
    async def scenario() -> None:
        repository = InMemoryBusinessRepository()
        body = _project_mutation(idempotency_key="concurrent-bound")
        user = UserContext(user_id="actor-a", role="admin", project_ids=["P1"])
        first, replay = await asyncio.gather(
            repository.commit_mutation(
                body,
                user=user,
                impact=_project_impact(),
                operation_id="operation-a",
                diagnostics_id="diagnostics-a",
            ),
            repository.commit_mutation(
                body,
                user=user,
                impact=_project_impact(),
                operation_id="operation-b",
                diagnostics_id="diagnostics-b",
            ),
        )

        assert replay.audit_id == first.audit_id
        assert replay.revision == first.revision == 1
        assert len(repository.mutations) == 1

    asyncio.run(scenario())


def test_in_memory_rejects_idempotency_key_reuse_across_mutation_and_import() -> None:
    async def scenario() -> None:
        repository = InMemoryBusinessRepository()
        user = UserContext(user_id="actor-a", role="admin", project_ids=["P1"])
        key = "cross-path-bound"
        await repository.commit_mutation(
            _project_mutation(idempotency_key=key),
            user=user,
            impact=_project_impact(),
            operation_id="operation-mutation",
            diagnostics_id="diagnostics-mutation",
        )

        with pytest.raises(MutationRejected) as rejected:
            await repository.import_source(
                SourceImportRequest(
                    source_kind="source_rows",
                    source_key="speed_lark",
                    base_revision=0,
                    rows=[{"record_key": "row-1", "amount": "1"}],
                    client_import_id=key,
                    idempotency_key=key,
                ),
                user=user,
                impact=ImpactGraph().resolve("import", "source_rows"),
                operation_id="operation-import",
                diagnostics_id="diagnostics-import",
            )

        assert rejected.value.status_code == 409
        assert rejected.value.code == "idempotency_key_reused"
        assert repository.source_imports == {}

    asyncio.run(scenario())


def test_postgres_shared_mutation_writers_lock_before_idempotency_lookup() -> None:
    assert "self._commit_mutation_in_transaction(" in inspect.getsource(
        PostgresBusinessRepository.commit_mutation,
    )
    for writer in (
        PostgresBusinessRepository._commit_mutation_in_transaction,
        PostgresBusinessRepository._import_ramp_source,
        PostgresBusinessRepository.import_source,
        PostgresBusinessRepository.queue_compute_job,
    ):
        source = inspect.getsource(writer)
        assert source.index("_lock_mutation_idempotency_key") < source.index(
            "_mutation_by_idempotency_key"
        )


def test_sqlite_source_import_preserves_exact_request_replay(tmp_path) -> None:
    repository = SQLiteBusinessRepository(str(tmp_path / "source-replay.db"))
    try:
        body = SourceImportRequest(
            source_kind="source_rows",
            source_key="speed_lark",
            base_revision=0,
            rows=[{"record_key": "row-1", "amount": "1"}],
            client_import_id="sqlite-source-replay",
            idempotency_key="sqlite-source-replay",
        )
        user = UserContext(user_id="editor", role="admin")
        impact = ImpactGraph().resolve("import", "source_rows")
        first = asyncio.run(
            repository.import_source(
                body,
                user=user,
                impact=impact,
                operation_id="operation-first",
                diagnostics_id="diagnostics-first",
            )
        )
        replay = asyncio.run(
            repository.import_source(
                body,
                user=user,
                impact=impact,
                operation_id="operation-replay",
                diagnostics_id="diagnostics-replay",
            )
        )

        assert replay.revision == first.revision == 1
        assert replay.source_batch_id == first.source_batch_id
    finally:
        repository.db.close()


def test_sqlite_idempotency_replay_rejects_different_financial_payload(tmp_path) -> None:
    repository = SQLiteBusinessRepository(str(tmp_path / "idempotency-bound.db"))
    try:
        MasterDataMirrorDAO(repository.db).upsert_project(
            "local", "P1", "Alpha", "", project_number="P-001"
        )
        repository.db.execute(
            """
            INSERT INTO cloud_cost_code_dict(
                org_id, code, description, level, created_at, updated_at
            ) VALUES('local','01-10-0000','General requirements group',2,'1','1')
            """
        )
        impact = ImpactGraph().resolve("upsert", "cost_code_override")
        user = UserContext(user_id="editor", role="editor", project_ids=["P1"])
        with pytest.raises(MutationRejected) as rejected:
            asyncio.run(
                repository.commit_mutation(
                    _cost_code_mutation(
                        idempotency_key="sqlite-spoofed-revision",
                        value="25",
                    ).model_copy(
                        update={
                            "revision_scope": "field",
                            "field_key": "attacker-key",
                        }
                    ),
                    user=user,
                    impact=impact,
                    operation_id="operation-spoofed-revision",
                    diagnostics_id="diagnostics-spoofed-revision",
                )
            )
        assert rejected.value.code == "invalid_revision_contract"

        with pytest.raises(MutationRejected) as rejected:
            asyncio.run(
                repository.commit_mutation(
                    _cost_code_mutation(
                        idempotency_key="sqlite-unquantizable",
                        value="1e100",
                    ),
                    user=user,
                    impact=impact,
                    operation_id="operation-unquantizable",
                    diagnostics_id="diagnostics-unquantizable",
                )
            )
        assert rejected.value.code == "invalid_amount"

        first = _cost_code_mutation(idempotency_key="sqlite-bound", value="-25.50")
        asyncio.run(
            repository.commit_mutation(
                first,
                user=user,
                impact=impact,
                operation_id="operation-first",
                diagnostics_id="diagnostics-first",
            )
        )

        with pytest.raises(MutationRejected) as cross_path:
            asyncio.run(
                repository.import_source(
                    SourceImportRequest(
                        source_kind="source_rows",
                        source_key="speed_lark",
                        base_revision=0,
                        rows=[{"record_key": "row-1", "amount": "1"}],
                        client_import_id="sqlite-bound",
                        idempotency_key="sqlite-bound",
                    ),
                    user=user,
                    impact=ImpactGraph().resolve("import", "source_rows"),
                    operation_id="operation-cross-path",
                    diagnostics_id="diagnostics-cross-path",
                )
            )
        assert cross_path.value.status_code == 409
        assert cross_path.value.code == "idempotency_key_reused"

        with pytest.raises(MutationRejected) as rejected:
            asyncio.run(
                repository.commit_mutation(
                    _cost_code_mutation(
                        idempotency_key="sqlite-bound",
                        value="-26.50",
                    ),
                    user=user,
                    impact=impact,
                    operation_id="operation-reused",
                    diagnostics_id="diagnostics-reused",
                )
            )

        assert rejected.value.status_code == 409
        assert rejected.value.code == "idempotency_key_reused"
        row = repository.db.fetchone(
            """
            SELECT override_value FROM cloud_cost_code_overrides
            WHERE org_id='local' AND project_id='P1'
              AND cost_code='01-10-0000' AND field_key='unincurred'
            """
        )
        assert row["override_value"] == "-25.50"
    finally:
        repository.db.close()
