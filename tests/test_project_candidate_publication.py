"""Directory-only publication reuses already authorized row mutation contracts."""

import asyncio
from copy import deepcopy

import pytest

from business_api.project_facts_publication import (
    PreparedCandidateFacts,
    _authority,
    bind_project_facts,
    compact_prepared_facts,
    prepare_project_candidates,
)
from business_api.runtime_snapshot_transfer import encode_published_payload, preencode_shared_json
from costflow.services.project_facts import project_facts_content_hash
from tests.test_project_fact_views import _fixture


class _CandidateCursor:
    def __init__(self, previous, project_rows):
        self.previous = deepcopy(previous)
        self.project_rows = project_rows
        self.queries = []

    async def execute(self, statement, parameters):
        self.queries.append(statement)

    async def fetchone(self):
        return self.previous

    async def fetchall(self):
        return self.project_rows


def _published_candidate_input():
    scope, facts = _fixture()
    native = facts["presentation_context"]["native"]
    native.update(project_id="project-1", project_ids=["project-1"], projection_revision="9",
                  scope_status_summary={"flow_projection_revision": "9", "flow_count": 2})
    initial = {"contract_ledger": {"state": "ready_empty", "revision": "1", "entries": [], "options": []}}
    facts["authority"] = _authority(scope, native=native, masters=[], candidates=initial)
    facts["presentation_context"]["candidate_sources"] = initial
    projects = [{"project_id": "project-1", "project_number": "P1", "project_name": "Renamed", "raw_json": {}}]
    candidates = {
        "sources": {},
        "contracts": {"source_complete": True, "projection_revision": "2", "contracts": [
            {"id": "new-contract", "project_id": "project-1", "contract_name": "New contract", "contract_amount": 123}],
            "lines": []},
        "project_master_rows": projects,
        "directory": {"project_master_rows": projects, "candidate_sources": {}},
        "shared_subtrees": preencode_shared_json([projects]),
        "directory_gzip": encode_published_payload({"project_master_rows": projects, "candidate_sources": {}}),
    }
    return facts, candidates, projects


def test_candidate_publication_reuses_row_authority_and_shared_project_directory(monkeypatch):
    import business_api.project_facts_publication as publication

    facts, candidates, projects = _published_candidate_input()
    original_candidates = deepcopy(candidates)
    original_gzip = encode_published_payload(facts)
    cursor = _CandidateCursor({"payload_gzip": original_gzip, "content_hash": project_facts_content_hash(facts),
                               "covered_jobs": ["prior-terminal"]}, projects)

    def forbidden_authority(*args, **kwargs):
        raise AssertionError("a directory-only publication must not rebuild every unchanged row mutation descriptor")

    monkeypatch.setattr(publication, "_authority", forbidden_authority)
    result = asyncio.run(prepare_project_candidates(cursor, org_id="local", project_id="project-1", candidate_inputs=candidates))
    assert isinstance(result, PreparedCandidateFacts)
    assert compact_prepared_facts(result) is result
    assert result.facts_gzip == original_gzip
    assert result.directory_gzip is candidates["directory_gzip"]
    assert len(result) == len(original_gzip) + len(result.directory_gzip) + len(result.overlay_gzip)
    updated, digest, _, _, covered = bind_project_facts(result, revision=10)
    assert digest == project_facts_content_hash(updated)
    assert bind_project_facts(result, revision=10)[0] == updated
    assert candidates == original_candidates
    assert updated["authority"] == facts["authority"]
    assert updated["leaves"] == facts["leaves"] and updated["source_records"] == facts["source_records"]
    assert updated["scope"]["facts"] == facts["scope"]["facts"]
    assert updated["scope"]["project_master_rows"] == projects
    assert covered == ["prior-terminal"]
    before_financial = facts["scope"]["project_financial_rows"][0]
    after_financial = updated["scope"]["project_financial_rows"][0]
    assert after_financial["values"]["financial_output_revision"] == before_financial["output_revision"]
    assert len(cursor.queries) == 1, "shared project directory must not be read again for every copied project"
    sources = updated["presentation_context"]["candidate_sources"]
    for descriptor in updated["authority"]["cost_code"].values():
        binding = descriptor.get("binding_values", {}).get("_contract_options_source")
        if binding:
            assert binding in sources, "unchanged row authority must reference newly refreshed scoped options"
    assert any(option["value"] == "new-contract" for key, source in sources.items()
               if key.startswith("contract_ledger:") for option in source["options"])


@pytest.mark.parametrize("corruption", ["content", "scope"])
def test_candidate_publication_still_rejects_corrupt_or_foreign_facts(corruption):
    from costflow.services.project_facts import ReadModelUnavailable

    facts, candidates, projects = _published_candidate_input()
    expected = project_facts_content_hash(facts)
    if corruption == "content":
        facts["leaves"][0]["split_amount"] = 999
    else:
        facts["project_id"] = "foreign-project"
        expected = project_facts_content_hash(facts)
    cursor = _CandidateCursor({"payload_gzip": encode_published_payload(facts), "content_hash": expected, "covered_jobs": []}, projects)
    with pytest.raises(ReadModelUnavailable):
        asyncio.run(prepare_project_candidates(cursor, org_id="local", project_id="project-1", candidate_inputs=candidates))
