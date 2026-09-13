"""Server policy and financial readiness stay independent from fact delivery."""

import pytest

from business_api.deferred_project_publication import (
    deferred_publication_enabled,
    project_facts_target_key,
    publication_request_scope,
    require_ready_project_inputs,
)
from business_api.read_models import ReadModelPending, ReadModelUnavailable


def test_new_job_policy_does_not_reinterpret_queued_jobs_or_accept_actor_mode(monkeypatch):
    actor_scope = {"publication_mode": "deferred_v1", "source_records": [], "financial_change": False}
    monkeypatch.delenv("BUSINESS_PROJECT_PUBLICATION_MODE", raising=False)
    old_job_scope = publication_request_scope("recalculate_project_rollups", actor_scope)
    assert old_job_scope == {"source_records": [], "financial_change": False}
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "deferred_v1")
    new_job_scope = publication_request_scope("recalculate_project_rollups", {**actor_scope, "publication_mode": "eager"})
    assert new_job_scope == actor_scope
    assert "publication_mode" not in old_job_scope
    assert "publication_mode" not in publication_request_scope("rebuild_split_rows", actor_scope)
    assert actor_scope["publication_mode"] == "deferred_v1"


def test_invalid_server_policy_fails_instead_of_silently_mixing_modes(monkeypatch):
    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", "defered")
    with pytest.raises(ValueError, match="BUSINESS_PROJECT_PUBLICATION_MODE"):
        deferred_publication_enabled()


def test_target_reuses_same_project_inputs_but_isolates_scope_and_financial_changes():
    identity = {"org_id": "local", "project_id": "p1", "input_hash": "a" * 64, "financial_output_revision": 8}
    target = project_facts_target_key(**identity)
    assert project_facts_target_key(**identity, display_revision=0) == target
    assert project_facts_target_key(**identity, display_revision=2) != target
    assert project_facts_target_key(**identity, display_revision=2) != project_facts_target_key(**identity, display_revision=3)
    for invalid in (True, -1, "2", None):
        with pytest.raises(ReadModelUnavailable):
            project_facts_target_key(**identity, display_revision=invalid)
    # Global financial publication F is deliberately not a target input. A
    # different project's publication can keep this immutable packet usable.
    assert project_facts_target_key(**{**identity, "financial_output_revision": "8"}) == target
    for key, value in (("org_id", "other"), ("project_id", "p2"), ("input_hash", "b" * 64),
                       ("financial_output_revision", 9)):
        assert project_facts_target_key(**{**identity, key: value}) != target
    with pytest.raises(ReadModelUnavailable):
        project_facts_target_key(**{**identity, "financial_output_revision": True})


@pytest.mark.parametrize("state", ["failed", "unsealed", "unknown"])
def test_missing_or_failed_seal_is_not_reported_as_progress(state):
    with pytest.raises(ReadModelUnavailable) as error:
        require_ready_project_inputs({"p1": {"state": "ready"}, "p2": {"state": state}})
    assert not isinstance(error.value, ReadModelPending)


def test_only_actual_durable_financial_work_reports_pending():
    require_ready_project_inputs({"p1": {"state": "ready"}})
    with pytest.raises(ReadModelPending):
        require_ready_project_inputs({"p1": {"state": "ready"}, "p2": {"state": "pending"}})
    with pytest.raises(ReadModelUnavailable) as error:
        require_ready_project_inputs({"p1": {"state": "pending"}, "p2": {"state": "failed"}})
    assert not isinstance(error.value, ReadModelPending)
