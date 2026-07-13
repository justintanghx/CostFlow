from __future__ import annotations

import asyncio

import pytest

from business_api.models import ImpactRule, MutationDryRunRequest, UserContext
from business_api.repository import InMemoryBusinessRepository, RevisionConflict


def _run(coro):
    return asyncio.run(coro)


def _impact() -> ImpactRule:
    return ImpactRule(
        operation="upsert",
        entity_type="project_profile",
        direct_tables=["cloud_project_profile"],
        read_models=["project_info"],
        compute_jobs=[],
        cache_scopes=["project_info"],
    )


def _field_mutation(field_key: str, *, mutation_id: str) -> MutationDryRunRequest:
    return MutationDryRunRequest(
        operation="upsert",
        entity_type="project_profile",
        entity_id="project-1",
        field_key=field_key,
        revision_scope="field",
        expected_revision=0,
        payload={"field_key": field_key, "new_value": mutation_id},
        client_mutation_id=mutation_id,
        idempotency_key=mutation_id,
        actor_session_id="session-1",
    )


def test_field_revisions_do_not_conflict_for_unrelated_fields() -> None:
    repository = InMemoryBusinessRepository()
    user = UserContext(user_id="user-1", project_ids=["project-1"])

    first = _run(
        repository.commit_mutation(
            _field_mutation("project_type", mutation_id="mutation-1"),
            user=user,
            impact=_impact(),
            operation_id="operation-1",
            diagnostics_id="diagnostics-1",
        )
    )
    second = _run(
        repository.commit_mutation(
            _field_mutation("cost_owner", mutation_id="mutation-2"),
            user=user,
            impact=_impact(),
            operation_id="operation-2",
            diagnostics_id="diagnostics-2",
        )
    )

    assert first.revision == second.revision == 1
    assert first.revision_scope == second.revision_scope == "field"
    assert first.entity_key.endswith(":project_type")
    assert second.entity_key.endswith(":cost_owner")


def test_same_field_conflict_returns_cloud_actor_time_and_value() -> None:
    repository = InMemoryBusinessRepository()
    user = UserContext(user_id="user-1", display_name="Alice", project_ids=["project-1"])
    first = _field_mutation("project_type", mutation_id="mutation-1")
    _run(
        repository.commit_mutation(
            first,
            user=user,
            impact=_impact(),
            operation_id="operation-1",
            diagnostics_id="diagnostics-1",
        )
    )

    with pytest.raises(RevisionConflict) as exc:
        _run(
            repository.commit_mutation(
                _field_mutation("project_type", mutation_id="mutation-stale"),
                user=user,
                impact=_impact(),
                operation_id="operation-stale",
                diagnostics_id="diagnostics-stale",
            )
        )

    assert exc.value.current_revision == 1
    assert exc.value.current_value == "mutation-1"
    assert exc.value.current_actor == "Alice"
    assert exc.value.current_modified_at


def test_projection_revision_is_read_only_and_cannot_guard_mutation() -> None:
    body = _field_mutation("project_type", mutation_id="mutation-projection").model_copy(
        update={"revision_scope": "projection"}
    )

    with pytest.raises(ValueError, match="projection revision"):
        _run(
            InMemoryBusinessRepository().commit_mutation(
                body,
                user=UserContext(user_id="user-1", project_ids=["project-1"]),
                impact=_impact(),
                operation_id="operation-1",
                diagnostics_id="diagnostics-1",
            )
        )
