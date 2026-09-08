"""Directory-only publication reuses already authorized row mutation contracts."""

import asyncio
import gzip
import json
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


@pytest.mark.parametrize("candidate_only", [False, True])
def test_binding_reuses_unchanged_json_members_with_exact_hash_and_occ(monkeypatch, candidate_only):
    import business_api.project_facts_publication as publication

    facts, candidates, projects = _published_candidate_input()
    original = deepcopy(facts)
    if candidate_only:
        cursor = _CandidateCursor({"payload_gzip": encode_published_payload(facts),
            "content_hash": project_facts_content_hash(facts), "covered_jobs": ["prior-terminal"]}, projects)
        prepared = asyncio.run(prepare_project_candidates(cursor, org_id="local", project_id="project-1", candidate_inputs=candidates))
    else:
        prepared = compact_prepared_facts({"facts": facts, "flow_identity": {
            "scope_key": "project-1", "authorized_project_ids": ["project-1"],
            "flow_projection_revision": "9", "flow_count": 2}}, directory=candidates["directory"],
            shared_subtrees=candidates["shared_subtrees"])
    encode = publication.encode_published_payload

    def checked_encode(payload, *, shared_subtrees=None):
        for key in ("source_records", "leaves", "profile", "supplier_masters", "payment_facts", "contract_links", "authority"):
            value = payload[key]
            assert shared_subtrees[id(value)][0] is value, "binding must not scan immutable facts a second time"
        assert sum(len(part) for _, parts in shared_subtrees.values() for part in parts) <= 8 * 1024 * 1024
        assert max(len(part) for _, parts in shared_subtrees.values() for part in parts) <= 64 * 1024
        encoded = encode(payload, shared_subtrees=shared_subtrees)
        assert encoded == encode(payload), "span reuse must preserve exact final transfer bytes"
        return encoded

    monkeypatch.setattr(publication, "encode_published_payload", checked_encode)
    updated, digest, _, encoded, _ = bind_project_facts(prepared, revision=10,
        directory=candidates["directory"], shared_subtrees=candidates["shared_subtrees"])
    assert updated["revision"] == "10"
    assert updated["component_revisions"]["project_rollup"] == 10
    assert updated["authority"] == original["authority"]
    assert updated["leaves"] == original["leaves"]
    assert json.loads(gzip.decompress(encoded)) == updated
    assert digest == project_facts_content_hash(updated)
    row = updated["scope"]["project_financial_rows"][0]
    assert row["output_revision"] == 10
    assert row["values"]["financial_output_revision"] == (original["scope"]["project_financial_rows"][0]["output_revision"]
                                                           if candidate_only else 10)


@pytest.mark.parametrize("raw", [b'{', b'[]', b'{"leaves":[]} trailing', b'{"leaves":[],}',
                                b'{7:[]}', b'{"leaves":NaN}', b'{"leaves":[],"leaves":[]}'])
def test_prepared_span_decoder_fails_closed_on_invalid_object(raw):
    from business_api.project_facts_publication import _decode_prepared_facts

    with pytest.raises(ValueError):
        _decode_prepared_facts(gzip.compress(raw))


def test_prepared_spans_keep_utf8_nested_decoder_semantics_and_preferences():
    from business_api.project_facts_publication import _decode_prepared_facts

    raw = b' { "leaves": [{"x":1,"x":2,"note":"\\u4e2d\\n"}], "preferences":{"owner":"private"} } '
    decoded, shared = _decode_prepared_facts(gzip.compress(raw))
    assert decoded == json.loads(raw)
    assert shared[id(decoded["leaves"])][0] is decoded["leaves"]
    assert id(decoded["preferences"]) not in shared
    assert json.loads(gzip.decompress(encode_published_payload(decoded, shared_subtrees=shared))) == {
        "leaves": [{"x": 2, "note": "中\n"}]}


def test_noncanonical_prepared_json_keeps_complete_bound_values_and_manifest_hash():
    facts, _, _ = _published_candidate_input()
    facts["profile"] = {"note": "中文\n", "ratio": 1.0}
    prepared = {"facts": facts, "flow_identity": {"scope_key": "project-1", "authorized_project_ids": ["project-1"],
        "flow_projection_revision": "9", "flow_count": 2}}
    # Valid whitespace, Unicode escapes, exponents and nested duplicate keys
    # need semantic equivalence; compressed bytes are not the source hash.
    text = json.dumps(prepared, ensure_ascii=True, indent=1).replace('"ratio": 1.0', '"ratio": 1e0, "ratio": 1.000')
    expected = bind_project_facts(json.loads(text), revision=10)
    actual = bind_project_facts(gzip.compress(text.encode()), revision=10)
    assert actual[:3] == expected[:3]
    assert actual[1] == project_facts_content_hash(actual[0])
    assert json.loads(gzip.decompress(actual[3])) == json.loads(gzip.decompress(expected[3])) == actual[0]


@pytest.mark.parametrize("invalid", ["nan", "overflow", "surrogate"])
def test_invalid_prepared_scalars_fail_before_cached_encoder(monkeypatch, invalid):
    import business_api.project_facts_publication as publication

    facts, _, _ = _published_candidate_input()
    facts["profile"] = {"bad": {"nan": float("nan"), "overflow": 1.0, "surrogate": "\ud800"}[invalid]}
    prepared = {"facts": facts, "flow_identity": {"scope_key": "project-1", "authorized_project_ids": ["project-1"],
        "flow_projection_revision": "9", "flow_count": 2}}
    text = json.dumps(prepared, ensure_ascii=True)
    if invalid == "overflow":
        text = text.replace('"bad": 1.0', '"bad": 1e999')

    def forbidden_encoder(*args, **kwargs):
        raise AssertionError("invalid decoded facts must fail their full hash before cached encoding")

    monkeypatch.setattr(publication, "encode_published_payload", forbidden_encoder)
    with pytest.raises((ValueError, UnicodeEncodeError)):
        bind_project_facts(gzip.compress(text.encode()), revision=10)


def test_prepared_spans_share_total_capacity_and_release_fallback_subtrees():
    from business_api.project_facts_publication import _decode_prepared_facts

    directory = []
    retained = {id(directory): (directory, (b" " * (64 * 1024),) * 127 + (b" " * (64 * 1024 - 8),))}
    original = {"leaves": ["long value"], "profile": {}}
    decoded, shared = _decode_prepared_facts(gzip.compress(json.dumps(original).encode()), shared_subtrees=retained)
    assert id(decoded["leaves"]) not in shared
    assert id(decoded["profile"]) in shared
    assert sum(len(part) for _, parts in shared.values() for part in parts) <= 8 * 1024 * 1024
    assert shared[id(directory)] is retained[id(directory)]
    assert retained.keys() == {id(directory)}, "a project must not mutate the transaction cache"
    assert json.loads(gzip.decompress(encode_published_payload(decoded, shared_subtrees=shared))) == original
