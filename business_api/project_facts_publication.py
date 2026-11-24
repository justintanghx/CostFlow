"""Prepare and bind canonical project facts without repeating financial calculations."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass

from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
from costflow.services.project_fact_views import _cost_code_source_values
from costflow.services.project_facts import pack_project_facts
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

from .financial_consistency import build_financial_contract
from .read_models import ReadModelUnavailable
from .runtime_snapshot_transfer import (
    CanonicalJsonSubtrees,
    encode_project_facts,
    encode_published_payload,
    preencode_project_json,
)
from .scope_status_summary import build_scope_status_summary

AUTHORITY_FIELDS = (
    "entity_type", "entity_id", "row_revision", "field_revisions", "editable_fields", "field_mutations", "row_actions",
)
MAX_PREPARED_BYTES = 128 * 1024 * 1024


class CanonicalPreparedFacts(bytes):
    """Private preparation bytes emitted by this canonical project producer."""

    def __new__(cls, value, *, directory_gzip=None):
        instance = super().__new__(cls, value)
        instance.directory_gzip = directory_gzip
        return instance


@dataclass(frozen=True)
class PreparedCandidateFacts:
    """Retain validated stored bytes plus a small replacement directory packet."""

    facts_gzip: bytes
    directory_gzip: bytes
    overlay_gzip: bytes
    directory: dict
    shared_subtrees: dict
    canonical: bool = False

    def __len__(self):
        # Count even shared directory references in every packet, so the
        # existing preparation limit remains a conservative upper bound.
        return len(self.facts_gzip) + len(self.directory_gzip) + len(self.overlay_gzip)


def _attach_shared_directory(facts, directory):
    if directory is not None:
        facts["scope"]["project_master_rows"] = directory["project_master_rows"]
        facts["presentation_context"]["candidate_sources"] = {
            **facts["presentation_context"]["candidate_sources"], **directory["candidate_sources"]}


def compact_prepared_facts(prepared, *, directory=None, shared_subtrees=None, directory_gzip=None):
    """Keep only compressed preparation bytes while other projects are built."""
    if isinstance(prepared, PreparedCandidateFacts):
        return prepared
    shared = shared_subtrees if isinstance(shared_subtrees, CanonicalJsonSubtrees) else None
    if directory is not None:
        # Keep the transaction's immutable directory once, not inside every
        # project's gzip. Bind its exact bytes before later projects can change
        # mutable candidate objects; the final published facts remain complete.
        if directory_gzip is None:
            directory_gzip = encode_published_payload(directory, shared_subtrees=shared)
        facts = prepared["facts"]
        context = facts["presentation_context"]
        prepared = {**prepared, "_shared_directory_hash": hashlib.sha256(directory_gzip).hexdigest(), "facts": {
            **facts, "scope": {key: value for key, value in facts["scope"].items() if key != "project_master_rows"},
            "presentation_context": {**context, "candidate_sources": {
                key: value for key, value in context["candidate_sources"].items()
                if key not in directory["candidate_sources"]}}}}
    encoded, _digest = encode_project_facts(prepared, shared_subtrees=shared)
    return CanonicalPreparedFacts(encoded, directory_gzip=directory_gzip)


def _decode_prepared_facts(encoded, *, shared_subtrees=None, wrapped=False, canonical=False, retain_spans=True):
    """Decode prepared UTF-8 JSON once and retain bounded, unchanged fact spans.

    Only the seven listed members remain immutable throughout binding. Their
    fragments belong to these newly decoded objects, never to a later project
    or transaction. Stored candidate facts were already hash/scope verified;
    binding hashes and encodes the complete final canonical pieces together.
    Canonical spans require producer provenance or the stored semantic-hash
    proof. Legacy publication calls disable span retention and reencode values;
    the default decoder remains usable for generic, noncanonical JSON pieces.
    """
    text = gzip.decompress(encoded).decode("utf-8")
    if canonical and shared_subtrees is not None and not isinstance(shared_subtrees, CanonicalJsonSubtrees):
        raise TypeError("project publication requires a canonical subtree cache")
    shared = (CanonicalJsonSubtrees if canonical else dict)(shared_subtrees or {})
    remaining = max(0, 8 * 1024 * 1024 - sum(len(part) for _, parts in shared.values() for part in parts))
    unchanged = {"source_records", "leaves", "profile", "supplier_masters", "payment_facts", "contract_links", "authority"}
    whitespace = json.decoder.WHITESPACE.match

    def invalid_constant(value):
        raise ValueError(f"nonfinite prepared JSON value: {value}")

    decoder = json.JSONDecoder(parse_constant=invalid_constant)

    def retain(value, start, end):
        nonlocal remaining
        if not retain_spans or type(value) not in (dict, list) or end - start > remaining:
            return
        parts, size = [], 0
        for index in range(start, end, 16 * 1024):
            # At most four UTF-8 bytes per character; no part exceeds 64 KiB.
            part = text[index:min(index + 16 * 1024, end)].encode("utf-8")
            size += len(part)
            if size > remaining:
                return
            parts.append(part)
        shared[id(value)] = (value, tuple(parts))
        remaining -= size

    def object_at(index, facts_object):
        if index >= len(text) or text[index] != "{":
            raise json.JSONDecodeError("prepared facts must be an object", text, index)
        result = {}
        index = whitespace(text, index + 1).end()
        if index < len(text) and text[index] == "}":
            return result, index + 1
        while True:
            key, index = decoder.raw_decode(text, index)
            if not isinstance(key, str) or key in result:
                raise json.JSONDecodeError("prepared object key is invalid or repeated", text, index)
            index = whitespace(text, index).end()
            if index >= len(text) or text[index] != ":":
                raise json.JSONDecodeError("Expecting ':' delimiter", text, index)
            start = whitespace(text, index + 1).end()
            value, end = (object_at(start, True) if not facts_object and key == "facts"
                          else decoder.raw_decode(text, start))
            result[key] = value
            if facts_object and key in unchanged:
                retain(value, start, end)
            index = whitespace(text, end).end()
            if index < len(text) and text[index] == "}":
                return result, index + 1
            if index >= len(text) or text[index] != ",":
                raise json.JSONDecodeError("Expecting ',' delimiter", text, index)
            index = whitespace(text, index + 1).end()

    try:
        decoded, end = object_at(whitespace(text, 0).end(), not wrapped)
    finally:
        # The recursive closure would otherwise retain this packet's text and
        # cache until cyclic GC, beyond the lifetime of its single binding.
        object_at = None
    if whitespace(text, end).end() != len(text):
        raise json.JSONDecodeError("Extra data", text, end)
    return decoded, shared


def _project_flow_authority_row(flow):
    code = str(flow["scope_cost_code"])
    code = UNCATEGORIZED_COST_CODE_BUCKET_ID if code == "(unrecognized)" else code
    stable = ":".join(str(flow[key]) for key in ("source_key", "record_key", "row_id"))
    return {"row_key": f"detail:{code}:{stable}", "values": {
        **_cost_code_source_values(flow), "row_id": flow["row_id"], "row_kind": "detail",
        "scope_cost_code": code, "recognized_cost_code_key": flow.get("recognized_cost_code", ""),
        "flow_amount": flow.get("flow_amount", ""), "split_amount": flow.get("split_amount", "")}}


def scalar_project_leaf_authority(flow, *, cost_code_rows):
    """Bind one committed leaf with the full publisher's server-only routes."""
    from costflow.services.project_fact_views import _scope_cost_code

    from .contract_candidates import bind_contract_candidates
    from .runtime_snapshots import runtime_row_authority

    entries = {str(row["code"]): row for row in cost_code_rows}
    code = _scope_cost_code(str(flow.get("recognized_cost_code") or flow.get("cost_code") or ""), entries)
    row = _project_flow_authority_row({**flow, "scope_cost_code": code})
    # Binding a scope reference does not require copying its candidate catalog.
    # The complete packet owns that independently verified shared catalog.
    row, = bind_contract_candidates([row], {}, allocation_lines=True)
    values = row["values"]
    native = {"project_id": flow["project_id"], "project_ids": [flow["project_id"]]}
    descriptor = runtime_row_authority("cost_code", row, values, native, row_key=row["row_key"])
    descriptor["binding_values"] = {"_contract_options_source": values["_contract_options_source"]}
    return {"schema_version": "project_leaf_authority.v1", "row_key": row["row_key"], "descriptor": descriptor}


def project_supplier_authority(masters, *, native):
    """Keep scalar and complete supplier routes bound to master revisions."""
    from .runtime_snapshots import runtime_row_authority

    section = {}
    for master in masters:
        key = f"supplier:master:{master['vendor_id']}"
        values = {"vendor_id": master["vendor_id"], "row_revision": master.get("revision", 0)}
        row = {"row_key": key, "values": values}
        descriptor = runtime_row_authority("supplier", row, values, native, row_key=key)
        section[key] = descriptor
        section[str(master["vendor_id"])] = descriptor
    return section


def unrecognized_scope_authority():
    """A stable read-only header for leaves outside the shared dictionary."""
    from .runtime_snapshots import runtime_row_authority

    key = f"scope:{UNCATEGORIZED_COST_CODE_BUCKET_ID}"
    values = {"row_kind": "header", "scope_cost_code": UNCATEGORIZED_COST_CODE_BUCKET_ID,
              "cost_code_description": "", "cost_code_level": 0, "cost_code_override_revisions": {}}
    row = {"row_key": key, "values": values}
    return {key: runtime_row_authority("cost_code", row, values, {}, row_key=key)}


def _authority(scope, *, native, masters, candidates):
    """Only the server declares mutation routes and OCC revisions.

    The retained normalizer supplies the exact same contracts as old clients.
    Its display values are discarded here, rather than stored for every view.
    """
    from .contract_candidates import bind_contract_candidates
    from .runtime_snapshots import runtime_row_authority

    codes = set(scope["entries"]) | set(scope["facts"])
    rows = []
    for code in sorted(codes):
        canonical = UNCATEGORIZED_COST_CODE_BUCKET_ID if code == "(unrecognized)" else code
        entry = scope["entries"].get(code, {})
        rows.append({"row_key": f"scope:{canonical}", "values": {
            "row_kind": "header", "scope_cost_code": canonical, "cost_code_description": entry.get("description", ""),
            "cost_code_level": entry.get("level", 0), "cost_code_override_revisions": {
                field: scope["cost_code_override_revisions"].get((code, field), 0)
                for field in ("incurred", "incurred_manual", "unincurred", "unincurred_remark")}}})
    rows.extend(_project_flow_authority_row(flow) for flow in scope["flows"])
    authority = {"supplier": project_supplier_authority(masters, native=native)}
    for view, view_rows in (("cost_code", rows),):
        if view == "cost_code":
            view_rows = bind_contract_candidates(view_rows, candidates, allocation_lines=True)
        section = authority.setdefault(view, {})
        for row in view_rows:
            values = row["values"]
            descriptor = runtime_row_authority(view, row, values, native, row_key=row["row_key"])
            if values.get("_contract_options_source"):
                descriptor["binding_values"] = {"_contract_options_source": values["_contract_options_source"]}
            section[str(row["row_key"])] = descriptor
    authority["cost_code"].update(unrecognized_scope_authority())
    return authority


async def prepare_publication_candidates(cur, *, org_id, project_ids, master_only=False):
    """Read protected shared directories once for this publication transaction."""
    from costflow.services.cloud_dropdown_candidates import (
        CONTRACT_SOURCE,
        PROJECT_SOURCE,
        build_candidate_source_payload,
        source_keys_for_view,
    )

    from .change_events import canonical_content_hash
    from .postgres_read_models import PostgresReadModelProvider, _project_is_sub_row
    from .project_analysis_outputs import _build_with_transaction_reader
    from .runtime_snapshot_builder import (
        _runtime_contract_candidate_payload,
        _runtime_dropdown_candidate_source,
    )

    def build(fetchall):
        provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall, query_runner_trust_jsonb=True)

        async def load():
            sources = {}
            for key in source_keys_for_view("cost_code"):
                if master_only and key == PROJECT_SOURCE:
                    # A project picker depends on the shared master, not every
                    # other project's independently editable profile/cells.
                    rows = fetchall("select p.project_id,p.project_number,p.project_name,"
                                    "p.raw_json as project_raw_json,coalesce(version.revision,p.revision,0) as revision "
                                    "from cloud_project_master p left join business_revisions version "
                                    "on version.entity_key='project_master:' || p.project_id "
                                    "where p.org_id=%s and coalesce(p.is_deleted,0)=0 "
                                    "order by coalesce(nullif(p.project_number,''),p.project_id),p.project_name", (org_id,))
                    sources[key] = build_candidate_source_payload(key,
                        [{**row, "project_number": row.get("project_number") or row["project_id"],
                          "is_sub_row": _project_is_sub_row(row)} for row in rows],
                        source_complete=True, empty_authority_verified=True, revision=canonical_content_hash(rows))
                elif key != CONTRACT_SOURCE:
                    sources[key] = await _runtime_dropdown_candidate_source(provider, key, project_ids=project_ids)
            try:
                contracts = await _runtime_contract_candidate_payload(provider, project_ids=project_ids)
            except Exception:
                contracts = {}  # Same visible unavailable contract picker as the single-project reader.
            projects = fetchall(
                "select project_id,project_number,project_name,raw_json from cloud_project_master "
                "where org_id=%s and coalesce(is_deleted,0)=0 order by project_id", (org_id,))
            directory = {"project_master_rows": projects, "candidate_sources": sources}
            shared = preencode_project_json([projects, *sources.values()])
            return {"sources": sources, "contracts": contracts, "project_master_rows": projects,
                    "directory": directory, "shared_subtrees": shared,
                    "directory_gzip": encode_published_payload(directory, shared_subtrees=shared)}

        return asyncio.run(load())

    return await _build_with_transaction_reader(cur, build)


def publication_project_candidates(inputs, project_id):
    from costflow.services.cloud_dropdown_candidates import CONTRACT_SOURCE

    from .contract_candidates import contract_candidate_catalog

    return {**inputs["sources"], CONTRACT_SOURCE: contract_candidate_catalog(inputs["contracts"], project_ids=(project_id,))}


def _refresh_contract_candidate_scopes(scope, candidates):
    """Refresh each picker scope once while retaining unchanged row authority."""
    from .contract_candidates import bind_contract_candidates

    def canonical(code):
        return UNCATEGORIZED_COST_CODE_BUCKET_ID if code == "(unrecognized)" else code

    scopes = {("", canonical(code)) for code in set(scope["entries"]) | set(scope["facts"])}
    scopes.update((str(flow.get("recognized_project_id") or flow.get("project_id") or "").strip(),
                   str(flow.get("recognized_cost_code") or canonical(flow["scope_cost_code"])))
                  for flow in scope["flows"])
    bind_contract_candidates(
        [{"values": {"recognized_project_id": project, "recognized_cost_code_key": code}}
         for project, code in sorted(scopes)], candidates, allocation_lines=True)


async def prepare_project_facts(cur, *, org_id, project_id, financial_values, source_coverage, financial_changed=True,
                                candidate_inputs=None, flow_identity=None, prepared_metadata=None,
                                transaction_directory=None):
    """Read one protected scope and prepare its bytes without a global counter lock."""
    import os

    from .analysis_projections import _load_cost_scope, _metadata
    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import _build_with_transaction_reader, read_contract_links
    from .runtime_snapshot_builder import _runtime_dropdown_candidate_sources
    from .widget_projections import payment_fact_payload

    if flow_identity is not None:
        if (not isinstance(flow_identity, dict) or flow_identity.get("scope_key") != project_id
            or flow_identity.get("authorized_project_ids") != [project_id]
            or type(flow_identity.get("flow_count")) is not int or flow_identity["flow_count"] < 0):
            raise ReadModelUnavailable("prepared flow identity is outside the project scope")
        revision = str(flow_identity.get("flow_projection_revision") or "")
        if not revision.isascii() or not revision.isdecimal() or int(revision) <= 0 or str(int(revision)) != revision:
            raise ReadModelUnavailable("prepared flow identity revision is unavailable")
        flow_identity = {**flow_identity, "authorized_project_ids": [project_id]}

    # Financial values are already calculated by prepare_project_rollup. The
    # final global output number is bound later without repeating any formulas.
    financial_rows = [{"project_id": project_id, "values": financial_values, "output_revision": 1}]

    def build(fetchall):
        metadata = (deepcopy(prepared_metadata) if prepared_metadata is not None else
                    _metadata(fetchall, org_id=org_id, view_key="cost_code", project_ids=(project_id,),
                              prepared_project_revision=1, transaction_directory=transaction_directory))
        if (not isinstance(metadata, dict) or not metadata.get("generated_at")
                or not isinstance(metadata.get("component_revisions"), dict)
                or metadata["component_revisions"].get("project_rollup") != 1):
            raise ReadModelUnavailable("prepared project metadata has no sealed input identity")
        scope = _load_cost_scope(fetchall, org_id=org_id, project_ids=(project_id,), metadata=metadata,
                                 prepared_financial_rows=financial_rows,
                                 include_inactive_flow_baseline=os.environ.get("BUSINESS_SCALAR_EDIT_MODE") == "atomic_v1")
        from .analysis_projections import read_project_supplier_masters

        masters = read_project_supplier_masters(fetchall, org_id=org_id,
            vendor_ids={str(row["vendor_id"]) for row in scope["flows"] if row.get("vendor_id")})
        profiles = fetchall("select main_living_area,main_garage_area,adu_living_area,adu_garage_area "
                            "from cloud_project_profile where org_id=%s and project_id=%s and coalesce(is_deleted,0)=0",
                            (org_id, project_id))
        provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall,
                                            query_runner_trust_jsonb=True,
                                            publication_source_coverage=source_coverage)
        candidates = (publication_project_candidates(candidate_inputs, project_id) if candidate_inputs is not None else
                      asyncio.run(_runtime_dropdown_candidate_sources(provider, view_key="cost_code", project_ids=(project_id,))))
        native = {**metadata, "project_id": project_id, "project_ids": [project_id], "projection_revision": "1",
                  "source_projection_coverage": source_coverage, "source_complete": True, "complete": True}
        links = read_contract_links(fetchall, org_id=org_id, project_ids=(project_id,))
        authority = _authority(scope, native=native, masters=masters, candidates=candidates)
        facts = pack_project_facts(scope, org_id=org_id, project_id=project_id, revision=1,
                                   component_revisions=metadata["component_revisions"],
                                   profile=dict(profiles[0]) if profiles else {}, supplier_masters=masters,
                                   payment_facts=payment_fact_payload(fetchall, org_id=org_id, project_ids=(project_id,),
                                     transaction_directory=transaction_directory,
                                       prepared_financial_rows=financial_rows,
                                       flow_events_from_project_leaves=os.environ.get("BUSINESS_SCALAR_EDIT_MODE") == "atomic_v1"),
                                   contract_links=links, authority=authority,
                                   presentation_context={"native": native, "candidate_sources": candidates},
                                   canonical_financial_values=os.environ.get("BUSINESS_SCALAR_EDIT_MODE") == "atomic_v1")
        identity = (flow_identity if flow_identity is not None else
                    provider.scope_status_flow_identity(scope_key=project_id, authorized_project_ids=(project_id,)))
        return {"facts": facts, "flow_identity": identity, "financial_changed": financial_changed}

    if not isinstance(source_coverage, dict) or source_coverage.get("complete") is not True:
        counts = dict((source_coverage or {}).get("missing_counts") or {})
        detail = ", ".join(f"{key}={int(value)}" for key, value in sorted(counts.items()))
        raise ReadModelUnavailable("project facts require complete source coverage" + (": " + detail if detail else ""))
    return await _build_with_transaction_reader(cur, build)


async def prepare_project_candidates(cur, *, org_id, project_id, candidate_inputs=None):
    """Refresh shared dropdowns without reading or recalculating project costs."""
    from costflow.services.cloud_dropdown_candidates import CONTRACT_SOURCE
    from costflow.services.project_facts import decode_project_facts, project_native_metadata

    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import _build_with_transaction_reader
    from .runtime_snapshot_builder import _runtime_dropdown_candidate_sources

    await cur.execute("select snapshot.payload_gzip,snapshot.content_hash,"
                      "coalesce(coverage.job_ids,snapshot.included_terminal_jobs) as covered_jobs "
                      "from business_project_analysis_heads head join business_project_runtime_snapshots snapshot "
                      "on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision and snapshot.content_hash=head.manifest#>>'{facts,content_hash}' "
                      "left join business_project_terminal_coverage coverage on coverage.org_id=snapshot.org_id "
                      "and coverage.content_hash=snapshot.terminal_coverage_hash "
                      "where head.org_id=%s and head.project_id=%s and snapshot.view_key='project_facts'",
                      (org_id, project_id))
    previous = await cur.fetchone()
    if previous is None:
        raise ReadModelUnavailable("candidate publication requires a prior complete fact bundle")

    def build(fetchall):
        # The digest was made from the persisted JSON. Verify the stored
        # compressed representation against it before reusing any row authority.
        encoded = bytes(previous["payload_gzip"])
        if not encoded:
            raise ReadModelUnavailable("candidate publication requires a complete fact transfer")
        facts, scope, canonical = decode_project_facts(gzip.decompress(encoded), expected_hash=previous["content_hash"],
                                                       expected_org_id=org_id, expected_project_id=project_id)
        provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall, query_runner_trust_jsonb=True)
        candidates = (publication_project_candidates(candidate_inputs, project_id) if candidate_inputs is not None else
                      asyncio.run(_runtime_dropdown_candidate_sources(provider, view_key="cost_code", project_ids=(project_id,))))
        native = project_native_metadata(facts)
        if candidate_inputs is not None:
            directory = candidate_inputs["directory"]
            shared = candidate_inputs["shared_subtrees"]
            directory_gzip = candidate_inputs["directory_gzip"]
        else:
            project_rows = list(fetchall(
                "select project_id,project_number,project_name,raw_json from cloud_project_master "
                "where org_id=%s and coalesce(is_deleted,0)=0 order by project_id", (org_id,)))
            directory = {"project_master_rows": project_rows,
                         "candidate_sources": {key: value for key, value in candidates.items() if key != CONTRACT_SOURCE}}
            shared = preencode_project_json([project_rows, *directory["candidate_sources"].values()])
            directory_gzip = encode_published_payload(directory, shared_subtrees=shared)
        _refresh_contract_candidate_scopes(scope, candidates)
        status = native["scope_status_summary"]
        identity = {"scope_key": project_id, "authorized_project_ids": [project_id],
                    "flow_projection_revision": status["flow_projection_revision"], "flow_count": status["flow_count"]}
        overlay = {"contract_candidates": {key: value for key, value in candidates.items()
                                           if key == CONTRACT_SOURCE or key.startswith(CONTRACT_SOURCE + ":")},
                   "flow_identity": identity, "included_terminal_jobs": list(previous["covered_jobs"])}
        return PreparedCandidateFacts(encoded, directory_gzip, encode_published_payload(overlay), directory, shared, canonical)

    return await _build_with_transaction_reader(cur, build)


def bind_project_facts(prepared, *, revision, directory=None, shared_subtrees=None, include_size=False):
    """Bind the committed financial counter; no source scans or business calculation."""
    from .runtime_snapshots import attach_financial_contract

    if isinstance(prepared, PreparedCandidateFacts):
        directory = prepared.directory
        shared_subtrees = prepared.shared_subtrees if isinstance(prepared.shared_subtrees, CanonicalJsonSubtrees) else None
        facts, shared_subtrees = _decode_prepared_facts(prepared.facts_gzip, shared_subtrees=shared_subtrees,
                                                       canonical=True, retain_spans=prepared.canonical)
        overlay = json.loads(gzip.decompress(prepared.overlay_gzip))
        facts["scope"]["project_master_rows"] = directory["project_master_rows"]
        facts["presentation_context"]["candidate_sources"] = {
            **directory["candidate_sources"], **overlay.pop("contract_candidates")}
        prepared = {**overlay, "financial_changed": False}
    elif isinstance(prepared, bytes):
        directory_gzip = getattr(prepared, "directory_gzip", None)
        shared_subtrees = shared_subtrees if isinstance(shared_subtrees, CanonicalJsonSubtrees) else None
        prepared, shared_subtrees = _decode_prepared_facts(prepared, shared_subtrees=shared_subtrees, wrapped=True,
            canonical=True, retain_spans=isinstance(prepared, CanonicalPreparedFacts))
        if "_shared_directory_hash" in prepared:
            if (not isinstance(directory_gzip, bytes)
                    or hashlib.sha256(directory_gzip).hexdigest() != prepared["_shared_directory_hash"]):
                raise ReadModelUnavailable("prepared project shared directory is unavailable or changed")
            # This private decoded tree cannot reuse stale identity-cached
            # fragments from the mutable preparation directory.
            directory = json.loads(gzip.decompress(directory_gzip))
        facts = prepared["facts"]  # Decoding already created an exclusively owned tree.
    else:
        facts = deepcopy(prepared["facts"])
        shared_subtrees = shared_subtrees if isinstance(shared_subtrees, CanonicalJsonSubtrees) else None
    _attach_shared_directory(facts, directory)
    facts["revision"] = str(revision)
    facts["component_revisions"]["project_rollup"] = int(revision)
    rows = facts["scope"]["project_financial_rows"]
    for row in rows:
        values = row["values"]
        if prepared.get("financial_changed", True):
            values["financial_output_revision"] = int(revision)
        else:
            values.setdefault("financial_output_revision", row["output_revision"])
        row["output_revision"] = int(revision)
    native = facts["presentation_context"]["native"]
    native["projection_revision"] = str(revision)
    native["component_revisions"] = facts["component_revisions"]
    financial = build_financial_contract(rows, scope_key=facts["project_id"])
    native = attach_financial_contract(native, financial, scope_key=facts["project_id"],
                                       project_ids=(facts["project_id"],))
    native["scope_status_summary"] = build_scope_status_summary(
        scope_key=facts["project_id"], authorized_project_ids=(facts["project_id"],),
        flow_identity=prepared["flow_identity"], financial_contract=financial)
    from costflow.services.project_facts import (
        CANONICAL_FINANCIAL_SCHEMA,
        compact_project_native_metadata,
    )

    facts["presentation_context"]["native"] = (compact_project_native_metadata(native)
        if facts["schema_version"] == CANONICAL_FINANCIAL_SCHEMA else native)
    if facts["schema_version"] == CANONICAL_FINANCIAL_SCHEMA:
        from costflow.services.project_bucket_hash import ProjectBucketIndex, project_bucket_index

        facts["bucket_manifest"] = project_bucket_index(facts, schema=ProjectBucketIndex.schema).manifest()
    encoded_result = encode_project_facts(facts, shared_subtrees=shared_subtrees, include_size=include_size)
    encoded, digest = encoded_result[:2]
    manifest = {"projection_revision": str(revision), "generated_at": str(native["generated_at"]),
                "schema_version": facts["schema_version"], "state": "ready", "missing_requirements": [],
                "presentation_contract_version": PRESENTATION_CONTRACT_VERSION,
                "total_count": len(facts["leaves"])}
    result = facts, digest, manifest, encoded, prepared.get("included_terminal_jobs")
    return (*result, encoded_result[2]) if include_size else result
