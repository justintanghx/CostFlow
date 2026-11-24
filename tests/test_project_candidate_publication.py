"""Directory-only publication reuses already authorized row mutation contracts."""

import asyncio
import gzip
import hashlib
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
from business_api.runtime_snapshot_transfer import (
    encode_project_facts,
    encode_published_payload,
    preencode_project_json,
)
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


def _published_candidate_input(*, canonical=False):
    scope, facts = _fixture()
    native = facts["presentation_context"]["native"]
    native.update(project_id="project-1", project_ids=["project-1"], projection_revision="9",
                  scope_status_summary={"flow_projection_revision": "9", "flow_count": 2})
    if canonical:
        from costflow.services.project_facts import pack_project_facts
        from costflow.services.scope_status_summary import build_scope_status_summary

        native["scope_status_summary"] = build_scope_status_summary(scope_key="project-1", authorized_project_ids=("project-1",),
            flow_identity={"scope_key": "project-1", "authorized_project_ids": ["project-1"],
                           "flow_projection_revision": "7", "flow_count": 2}, financial_contract=native["financial_contract"])
        facts = pack_project_facts(scope, org_id="local", project_id="project-1", revision=9,
            component_revisions=facts["component_revisions"], presentation_context={"native": native},
            canonical_financial_values=True)
    initial = {"contract_ledger": {"state": "ready_empty", "revision": "1", "entries": [], "options": []}}
    facts["authority"] = _authority(scope, native=native, masters=[], candidates=initial)
    facts["presentation_context"]["candidate_sources"] = initial
    projects = [{"project_id": "project-1", "project_number": "P1", "project_name": "Renamed", "raw_json": {}}]
    candidates = {
        "sources": {},
        "contracts": {"source_complete": True, "projection_revision": "2", "contracts": [
            {"id": "new-contract", "project_id": "project-1", "contract_name": "New contract", "contract_amount": 123}],
            "lines": [{"id": "new-line", "contract_id": "new-contract", "project_id": "project-1",
                       "scope_cost_code": "01-00-0010", "split_amount": 123}]},
        "project_master_rows": projects,
        "directory": {"project_master_rows": projects, "candidate_sources": {}},
        "shared_subtrees": preencode_project_json([projects]),
        "directory_gzip": encode_published_payload({"project_master_rows": projects, "candidate_sources": {}}),
    }
    return facts, candidates, projects


@pytest.mark.parametrize("canonical", [False, True])
def test_candidate_publication_reuses_row_authority_and_shared_project_directory(monkeypatch, canonical):
    import business_api.project_facts_publication as publication

    facts, candidates, projects = _published_candidate_input(canonical=canonical)
    original_candidates = deepcopy(candidates)
    original_gzip = encode_published_payload(facts)
    cursor = _CandidateCursor({"payload_gzip": original_gzip, "content_hash": project_facts_content_hash(facts),
                               "covered_jobs": ["prior-terminal"]}, projects)

    def forbidden_authority(*args, **kwargs):
        raise AssertionError("a directory-only publication must not rebuild every unchanged row mutation descriptor")

    monkeypatch.setattr(publication, "_authority", forbidden_authority)
    result = asyncio.run(prepare_project_candidates(cursor, org_id="local", project_id="project-1", candidate_inputs=candidates))
    assert isinstance(result, PreparedCandidateFacts)
    assert result.canonical is False, "legacy gzip must use semantic verification and avoid raw-span hashing"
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
    if canonical:
        from costflow.services.project_facts import project_native_metadata

        assert "facts" not in updated["scope"]
        assert "scope_status_summary" not in updated["presentation_context"]["native"]
        assert project_native_metadata(updated)["scope_status_summary"]["flow_projection_revision"] == "7"
        assert project_native_metadata(updated)["scope_status_summary"]["flow_count"] == 2
    else:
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
    assert any(option["value"] == "new-line" for key, source in sources.items()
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
@pytest.mark.parametrize("include_size", [False, True])
@pytest.mark.parametrize("canonical", [False, True])
def test_binding_reuses_unchanged_json_members_with_exact_hash_and_occ(monkeypatch, candidate_only, include_size, canonical):
    import business_api.project_facts_publication as publication

    facts, candidates, projects = _published_candidate_input(canonical=canonical)
    original = deepcopy(facts)
    if candidate_only:
        cursor = _CandidateCursor({"payload_gzip": encode_project_facts(facts)[0],
            "content_hash": project_facts_content_hash(facts), "covered_jobs": ["prior-terminal"]}, projects)
        prepared = asyncio.run(prepare_project_candidates(cursor, org_id="local", project_id="project-1", candidate_inputs=candidates))
        assert prepared.canonical is True
    else:
        prepared = compact_prepared_facts({"facts": facts, "flow_identity": {
            "scope_key": "project-1", "authorized_project_ids": ["project-1"],
            "flow_projection_revision": "9", "flow_count": 2}}, directory=candidates["directory"],
            shared_subtrees=candidates["shared_subtrees"])
    encode = publication.encode_project_facts

    def checked_encode(payload, *, shared_subtrees=None, include_size=False):
        for key in ("source_records", "leaves", "profile", "supplier_masters", "payment_facts", "contract_links", "authority"):
            value = payload[key]
            assert shared_subtrees[id(value)][0] is value, "binding must not scan immutable facts a second time"
        assert sum(len(part) for _, parts in shared_subtrees.values() for part in parts) <= 8 * 1024 * 1024
        assert max(len(part) for _, parts in shared_subtrees.values() for part in parts) <= 64 * 1024
        encoded = encode(payload, shared_subtrees=shared_subtrees, include_size=include_size)
        assert encoded == encode(payload, include_size=include_size), "span reuse must preserve exact final transfer bytes"
        return encoded

    monkeypatch.setattr(publication, "encode_project_facts", checked_encode)
    bound = bind_project_facts(prepared, revision=10,
        directory=candidates["directory"], shared_subtrees=candidates["shared_subtrees"], include_size=include_size)
    assert len(bound) == (6 if include_size else 5)
    updated, digest, _, encoded, _ = bound[:5]
    if include_size:
        assert bound[5] == len(gzip.decompress(encoded))
    assert updated["revision"] == "10"
    assert updated["component_revisions"]["project_rollup"] == 10
    assert updated["authority"] == original["authority"]
    assert updated["leaves"] == original["leaves"]
    assert json.loads(gzip.decompress(encoded)) == updated
    assert digest == project_facts_content_hash(updated)
    row = updated["scope"]["project_financial_rows"][0]
    if canonical:
        from costflow.services.project_bucket_hash import verify_project_bucket_manifest
        from costflow.services.project_facts import project_facts_v2

        assert verify_project_bucket_manifest(updated).root == updated["bucket_manifest"]["root"]
        assert "bucket_manifest" not in project_facts_v2(updated)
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

    original = publication.encode_project_facts

    def checked_encoder(payload, *, shared_subtrees=None, include_size=False):
        # Noncanonical legacy bytes cannot lend unvalidated raw spans to SHA.
        assert id(payload["profile"]) not in shared_subtrees
        return original(payload, shared_subtrees=shared_subtrees, include_size=include_size)

    monkeypatch.setattr(publication, "encode_project_facts", checked_encoder)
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


def test_canonical_project_publication_keeps_every_materialized_view_and_owned_input():
    import hashlib

    from business_api.project_facts_publication import CanonicalPreparedFacts
    from costflow.services.project_fact_snapshot import materialize_project_view
    from costflow.services.project_fact_views import build_project_view_native
    from costflow.services.project_facts import VIEW_KEYS
    from tests.test_project_facts_runtime import _bundle

    facts = _bundle()
    facts["payment_facts"] = {"schema_version": "project_payment_facts.v1", "project_ids": ["project-1"],
        "events": [["project-1", "01-01-0010", "2026-09-08", 3.25],
                   ["project-1", "01-01-0020", "2026-08-07", -1.5]], "context": {}}
    facts["presentation_context"]["native"]["scope_status_summary"] = {
        "flow_projection_revision": "9", "flow_count": len(facts["leaves"])}
    prepared = {"facts": facts, "flow_identity": {"scope_key": "project-1", "authorized_project_ids": ["project-1"],
        "flow_projection_revision": "9", "flow_count": len(facts["leaves"])}}
    original = deepcopy(prepared)
    packet = compact_prepared_facts(prepared)
    assert isinstance(packet, CanonicalPreparedFacts)
    updated, digest, manifest, encoded, _ = bind_project_facts(packet, revision=10)
    raw = gzip.decompress(encoded)
    decoded = json.loads(raw)
    assert hashlib.sha256(raw).hexdigest() == project_facts_content_hash(decoded) == digest
    assert prepared == original and updated == decoded
    legacy = gzip.compress(json.dumps(original, ensure_ascii=True, indent=1).encode())
    fallback = bind_project_facts(legacy, revision=10)
    assert fallback[:3] == (updated, digest, manifest)
    for view in VIEW_KEYS:
        kwargs = {"expected_hash": digest, "expected_org_id": "local", "expected_project_id": "project-1"}
        assert build_project_view_native(decoded, view, **kwargs) == build_project_view_native(fallback[0], view, **kwargs)
        if view != "cost_summary":  # Its editable directory has a separate runtime authority contract.
            assert materialize_project_view(decoded, view, **kwargs) == materialize_project_view(fallback[0], view, **kwargs)


def test_canonical_encoder_cancellation_drains_before_publication_returns(monkeypatch):
    import threading

    import business_api.project_facts_publication as publication
    from business_api.project_analysis_outputs import _build_with_transaction_reader

    facts, _, _ = _published_candidate_input()
    prepared = compact_prepared_facts({"facts": facts, "flow_identity": {
        "scope_key": "project-1", "authorized_project_ids": ["project-1"],
        "flow_projection_revision": "9", "flow_count": 2}})
    entered, release, completed = threading.Event(), threading.Event(), threading.Event()
    original = publication.encode_project_facts

    def controlled(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        result = original(*args, **kwargs)
        completed.set()
        return result

    monkeypatch.setattr(publication, "encode_project_facts", controlled)

    async def scenario():
        task = asyncio.create_task(_build_with_transaction_reader(None,
            lambda _fetchall: bind_project_facts(prepared, revision=10)))
        try:
            for _ in range(1000):
                if entered.is_set():
                    break
                await asyncio.sleep(.001)
            assert entered.is_set()
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done() and not completed.is_set()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 10)
        assert completed.is_set()

    asyncio.run(scenario())


@pytest.mark.parametrize("change", [
    {"scope_key": "project-2"}, {"authorized_project_ids": ["project-1", "project-2"]},
    {"authorized_project_ids": ["project-1", "project-1"]}, {"flow_count": -1},
    {"flow_count": True}, {"flow_count": 1.5}, {"flow_projection_revision": "0"},
    {"flow_projection_revision": "01"}, {"flow_projection_revision": "1.0"},
    {"flow_projection_revision": True},
])
def test_prepared_flow_identity_rejects_invalid_scope_and_values_before_reading(change):
    from business_api.project_facts_publication import prepare_project_facts
    from costflow.services.project_facts import ReadModelUnavailable

    identity = {"scope_key": "project-1", "authorized_project_ids": ["project-1"],
                "flow_projection_revision": "3", "flow_count": 1, **change}
    with pytest.raises(ReadModelUnavailable, match="prepared flow identity"):
        asyncio.run(prepare_project_facts(None, org_id="local", project_id="project-1", financial_values={},
            source_coverage={"complete": True}, flow_identity=identity))


def test_canonical_spans_and_directory_share_one_eight_mib_budget():
    from business_api.project_facts_publication import _decode_prepared_facts

    directory, other = ["a" * (3 * 1024 * 1024)], ["b" * (3 * 1024 * 1024)]
    shared = preencode_project_json([directory, other])
    before = set(shared)
    payload = {"leaves": ["z" * (3 * 1024 * 1024)], "profile": {"small": 1}}
    encoded, _digest = encode_project_facts(payload)
    decoded, retained = _decode_prepared_facts(encoded, shared_subtrees=shared, canonical=True)
    assert decoded == payload
    assert id(decoded["leaves"]) not in retained
    assert id(decoded["profile"]) in retained
    assert set(shared) == before
    assert sum(len(part) for _, parts in retained.values() for part in parts) <= 8 * 1024 * 1024
    assert max(len(part) for _, parts in retained.values() for part in parts) <= 64 * 1024
    assert encode_project_facts(decoded, shared_subtrees=retained) == encode_project_facts(payload)

@pytest.mark.parametrize("oversized", [False, True])
def test_candidate_only_rebuild_bounds_live_packets_not_total(monkeypatch, oversized):
    from types import SimpleNamespace

    import business_api.dependency_scopes as dependencies
    import business_api.ledger_comparison_refresh as ledger
    import business_api.project_analysis_outputs as outputs
    import business_api.project_facts_publication as facts
    import business_api.project_rollup_jobs as rollups
    import business_api.project_runtime_outputs as runtime

    events = []
    class Cursor:
        async def execute(self, *args):
            pass
        async def fetchall(self):
            return [{"project_id": value} for value in ("one", "two", "three")]
    async def fixed(value, *args, **kwargs):
        return value
    monkeypatch.setattr(dependencies, "lock_projection_scope", lambda *a: fixed(SimpleNamespace(scope=SimpleNamespace(global_write=True))))
    monkeypatch.setattr(dependencies, "validate_projection_scope", lambda *a: fixed(None))
    monkeypatch.setattr(dependencies, "candidate_directory_hash", lambda *a: fixed("new-directory"))
    monkeypatch.setattr(ledger, "refresh_ledger_comparisons", lambda *a: fixed(set()))
    monkeypatch.setattr(rollups, "prepare_project_rollup", lambda *a: fixed(SimpleNamespace(replay=None, values_by_project={})))
    monkeypatch.setattr(rollups, "publish_prepared_project_rollup", lambda *a: fixed(SimpleNamespace(output_revision=2)))
    monkeypatch.setattr(runtime, "load_publication_terminal_jobs", lambda *a: fixed([]))
    monkeypatch.setattr(facts, "prepare_publication_candidates", lambda *a, **k: fixed({"shared_subtrees": {}}))
    async def candidate(*args, project_id, **kwargs):
        events.append(("prepare", project_id))
        return b"x" * (101 if oversized and project_id == "two" else 60)
    async def publish(*args, project_id, prepared, **kwargs):
        events.append(("publish", project_id))
        assert len(prepared) == 60
    async def reader(cur, callback):
        return callback(None)
    monkeypatch.setattr(facts, "prepare_project_candidates", candidate)
    monkeypatch.setattr(facts, "compact_prepared_facts", lambda packet, **kwargs: packet)
    monkeypatch.setattr(facts, "MAX_PREPARED_BYTES", 100)
    monkeypatch.setattr(outputs, "_build_with_transaction_reader", reader)
    monkeypatch.setattr(outputs, "publish_project_analysis", publish)
    if oversized:
        from business_api.read_models import ReadModelUnavailable
        with pytest.raises(ReadModelUnavailable, match="bounded prepared-data"):
            asyncio.run(outputs.rebuild_project_analysis(Cursor(), {}))
        assert events == [("prepare", "one"), ("publish", "one"), ("prepare", "two")]
    else:
        asyncio.run(outputs.rebuild_project_analysis(Cursor(), {}))
        assert events == [(action, project) for project in ("one", "two", "three") for action in ("prepare", "publish")]


@pytest.mark.parametrize("canonical", [False, True])
@pytest.mark.parametrize("financial_changed", [False, True])
def test_full_preparation_shares_frozen_directory_without_changing_bound_facts(canonical, financial_changed):
    facts, candidates, projects = _published_candidate_input(canonical=canonical)
    directory = candidates["directory"]
    directory["candidate_sources"]["project_info"] = {"options": [{"value": "project-1", "label": "Original"}]}
    frozen_directory = encode_published_payload(directory)
    prepared = {"facts": facts, "flow_identity": {"scope_key": "project-1", "authorized_project_ids": ["project-1"],
        "flow_projection_revision": "9", "flow_count": 2}, "financial_changed": financial_changed,
        "included_terminal_jobs": ["prior-terminal"]}
    original = deepcopy(prepared)
    expected = bind_project_facts(deepcopy(prepared), revision=10, directory=deepcopy(directory), include_size=True)
    packet = compact_prepared_facts(prepared, directory=directory, directory_gzip=frozen_directory)
    private = json.loads(gzip.decompress(packet))
    assert "project_master_rows" not in private["facts"]["scope"]
    assert "project_info" not in private["facts"]["presentation_context"]["candidate_sources"]
    assert packet.directory_gzip is frozen_directory
    assert prepared == original
    projects[0]["project_name"] = "Changed after preparation"
    directory["candidate_sources"]["project_info"]["options"][0]["label"] = "Changed"
    actual = bind_project_facts(packet, revision=10, directory=directory, include_size=True)
    assert actual == expected, "full facts, metadata, finances, canonical hash and transfer must remain identical"
    from business_api.read_models import ReadModelUnavailable
    with pytest.raises(ReadModelUnavailable, match="shared directory"):
        bind_project_facts(bytes(packet), revision=10, directory=directory)
    packet.directory_gzip = encode_published_payload(directory)
    with pytest.raises(ReadModelUnavailable, match="shared directory"):
        bind_project_facts(packet, revision=10)


@pytest.mark.parametrize("canonical", [False, True])
@pytest.mark.parametrize("capacity", ["all_projects", "shared_too_large", "packet_too_large", "prestate_too_large", "scoped"])
def test_active_rebuild_retains_shared_directory_once_and_enforces_capacity(monkeypatch, capacity, canonical):
    from types import SimpleNamespace

    import business_api.analysis_projections as analysis
    import business_api.dependency_scopes as dependencies
    import business_api.ledger_comparison_refresh as ledger
    import business_api.project_analysis_outputs as outputs
    import business_api.project_facts_publication as publication
    import business_api.project_rollup_jobs as rollups
    import business_api.project_runtime_outputs as runtime
    from business_api.postgres_read_models import PostgresReadModelProvider

    facts, _, _ = _published_candidate_input(canonical=canonical)
    # Each project's own facts are large enough that retaining the complete
    # batch exceeds the limit even after removing every shared directory.
    facts["profile"]["capacity_probe"] = "".join(hashlib.sha256(str(index).encode()).hexdigest() for index in range(600))
    metadata = {"generated_at": facts["presentation_context"]["native"]["generated_at"],
                "component_revisions": deepcopy(facts["component_revisions"])}
    values = facts["scope"]["project_financial_rows"][0]["values"]
    values["prestate_marker"] = "original"
    projects = [{"project_id": str(index), "project_name": hashlib.sha256(str(index).encode()).hexdigest()}
                for index in range(300)]
    directory = {"project_master_rows": projects, "candidate_sources": {}}
    shared = preencode_project_json([projects])
    directory_gzip = encode_published_payload(directory)
    candidates = {"directory": directory, "directory_gzip": directory_gzip, "shared_subtrees": shared}
    packet = {"facts": facts, "flow_identity": {"scope_key": "project-1", "authorized_project_ids": ["project-1"],
        "flow_projection_revision": "9", "flow_count": 2}, "financial_changed": True}
    packet_size = len(compact_prepared_facts(deepcopy(packet), directory=directory))
    shared_size = (outputs._serialized_preparation_bytes(directory) + len(directory_gzip)
                   + sum(len(part) for _, parts in shared.values() for part in parts))
    directory_rows = [json.dumps({"org_id": "local", **project}) for project in projects[:10]]
    captured_size = len(("[" + ",".join(directory_rows) + "]").encode("utf-8"))
    prestate_size = outputs._serialized_preparation_bytes(metadata) * 10 + outputs._serialized_preparation_bytes(values)
    limit = shared_size + captured_size + prestate_size + packet_size * 2
    assert shared_size + packet_size * 10 > limit
    if capacity == "shared_too_large":
        limit = shared_size - 1
    elif capacity == "packet_too_large":
        limit = shared_size + captured_size + prestate_size + 1
    elif capacity == "prestate_too_large":
        limit = shared_size + captured_size + prestate_size - 1
    elif capacity == "scoped":
        limit = shared_size + packet_size * 11
    events, published = [], []
    state = {"published": False, "fallback": deepcopy(values)}
    class Cursor:
        directory_result = None

        async def execute(self, statement, *args):
            if "pg_typeof(project.org_id)" in statement:
                self.directory_result = iter([dict(org_id="text", project_id="text",
                    project_number="text", project_name="text", raw_json="jsonb",
                    revision="bigint", is_deleted="integer")])
            elif "to_jsonb(project)::text as row_json" in statement:
                self.directory_result = iter({"row_json": row} for row in directory_rows)
            else:
                self.directory_result = None

        async def fetchall(self):
            return []

        async def fetchone(self):
            if self.directory_result is not None:
                return next(self.directory_result, None)
            events.append(("fallback", "9"))
            assert not state["published"]
            return {"values": deepcopy(state["fallback"])}
    async def fixed(value, *args, **kwargs):
        return value
    def read_metadata(*args, project_ids, **kwargs):
        events.append(("metadata", project_ids[0]))
        assert not state["published"], "metadata must be sealed before the financial head advances"
        return deepcopy(metadata)
    async def prepare(*args, project_id, **kwargs):
        events.append(("prepare", project_id))
        assert kwargs["financial_values"] == values, "ledger-only values must retain the pre-publication state"
        sealed = kwargs.get("prepared_metadata") or read_metadata(project_ids=(project_id,))
        assert sealed == metadata
        result = deepcopy(packet)
        result["facts"]["presentation_context"]["native"].update(deepcopy(sealed))
        return result
    async def publish_rollup(*args):
        state["published"] = True
        state["fallback"] = {**values, "prestate_marker": "changed by publication"}
        events.append(("financial", "all"))
        return SimpleNamespace(output_revision=10)
    async def publish(*args, project_id, prepared, **kwargs):
        events.append(("publish", project_id))
        assert prepared.directory_gzip is directory_gzip
        assert bind_project_facts(prepared, revision=10) == bind_project_facts(deepcopy(packet), revision=10, directory=directory)
        published.append(project_id)
    async def reader(cur, callback):
        return callback(None)
    monkeypatch.setattr(dependencies, "lock_projection_scope", lambda *a: fixed(SimpleNamespace(
        scope=SimpleNamespace(global_write=capacity != "scoped"))))
    monkeypatch.setattr(dependencies, "validate_projection_scope", lambda *a: fixed(None))
    monkeypatch.setattr(dependencies, "candidate_directory_hash", lambda *a: fixed("directory"))
    monkeypatch.setattr(ledger, "refresh_ledger_comparisons", lambda *a: fixed({"9"}))
    monkeypatch.setattr(rollups, "prepare_project_rollup", lambda *a: fixed(SimpleNamespace(
        replay=None, values_by_project={str(index): deepcopy(values) for index in range(9)}, financial_changed=True)))
    monkeypatch.setattr(rollups, "publish_prepared_project_rollup", publish_rollup)
    monkeypatch.setattr(analysis, "_metadata", read_metadata)
    monkeypatch.setattr(runtime, "load_publication_terminal_jobs", lambda *a: fixed([]))
    monkeypatch.setattr(publication, "prepare_publication_candidates", lambda *a, **k: fixed(candidates))
    monkeypatch.setattr(publication, "prepare_project_facts", prepare)
    monkeypatch.setattr(publication, "MAX_PREPARED_BYTES", limit)
    monkeypatch.setattr(outputs, "_build_with_transaction_reader", reader)
    monkeypatch.setattr(outputs, "publish_project_analysis", publish)
    monkeypatch.setattr(PostgresReadModelProvider, "project_input_coverage", lambda *a, **k: {"complete": True})
    monkeypatch.setattr(PostgresReadModelProvider, "publication_flow_identities", lambda *a, **k: {str(index): None for index in range(10)})
    if capacity in {"all_projects", "scoped"}:
        asyncio.run(outputs.rebuild_project_analysis(Cursor(), {}))
        assert published == [str(index) for index in range(10)]
        if capacity == "scoped":
            assert events[:22] == [*((action, str(index)) for index in range(9) for action in ("prepare", "metadata")),
                                   ("fallback", "9"), ("prepare", "9"), ("metadata", "9"), ("financial", "all")]
            assert events[22:] == [("publish", str(index)) for index in range(10)]
        else:
            assert events[:12] == [*(("metadata", str(index)) for index in range(9)),
                                   ("fallback", "9"), ("metadata", "9"), ("financial", "all")]
            assert events[12:] == [(action, str(index)) for index in range(10) for action in ("prepare", "publish")]
    else:
        from business_api.read_models import ReadModelUnavailable
        with pytest.raises(ReadModelUnavailable, match="bounded prepared-data"):
            asyncio.run(outputs.rebuild_project_analysis(Cursor(), {}))
        assert published == []
        assert state["published"] is (capacity == "packet_too_large")
