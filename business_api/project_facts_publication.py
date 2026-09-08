"""Prepare canonical project facts before taking the short publication lock."""

from __future__ import annotations

import asyncio
import gzip
import json
from copy import deepcopy

from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID
from costflow.services.project_fact_views import _cost_code_source_values
from costflow.services.project_facts import pack_project_facts, project_facts_content_hash
from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

from .financial_consistency import build_financial_contract
from .read_models import ReadModelUnavailable
from .runtime_snapshot_transfer import encode_published_payload
from .scope_status_summary import build_scope_status_summary

AUTHORITY_FIELDS = (
    "entity_type", "entity_id", "row_revision", "field_revisions", "editable_fields", "field_mutations", "row_actions",
)
MAX_PREPARED_BYTES = 128 * 1024 * 1024


def compact_prepared_facts(prepared):
    """Keep only compressed preparation bytes while other projects are built."""
    return encode_published_payload(prepared)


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
                for field in ("incurred", "unincurred", "unincurred_remark")}}})
    for flow in scope["flows"]:
        code = str(flow["scope_cost_code"])
        code = UNCATEGORIZED_COST_CODE_BUCKET_ID if code == "(unrecognized)" else code
        stable = ":".join(str(flow[key]) for key in ("source_key", "record_key", "row_id"))
        rows.append({"row_key": f"detail:{code}:{stable}", "values": {
            **_cost_code_source_values(flow), "row_id": flow["row_id"], "row_kind": "detail",
            "scope_cost_code": code, "recognized_cost_code_key": flow.get("recognized_cost_code", ""),
            "flow_amount": flow.get("flow_amount", ""), "split_amount": flow.get("split_amount", "")}})
    suppliers = [{"row_key": f"supplier:master:{row['vendor_id']}", "values": {
        "vendor_id": row["vendor_id"], "row_revision": row.get("revision", 0)}} for row in masters]
    authority = {}
    for view, view_rows in (("cost_code", rows), ("supplier", suppliers)):
        if view == "cost_code":
            view_rows = bind_contract_candidates(view_rows, candidates)
        section = authority.setdefault(view, {})
        for row in view_rows:
            values = row["values"]
            descriptor = runtime_row_authority(view, row, values, native, row_key=row["row_key"])
            if values.get("_contract_options_source"):
                descriptor["binding_values"] = {"_contract_options_source": values["_contract_options_source"]}
            section[str(row["row_key"])] = descriptor
            if view == "supplier":
                section[str(values["vendor_id"])] = descriptor
    return authority


async def prepare_publication_candidates(cur, *, org_id, project_ids):
    """Read protected shared directories once for this publication transaction."""
    from costflow.services.cloud_dropdown_candidates import CONTRACT_SOURCE, source_keys_for_view

    from .postgres_read_models import PostgresReadModelProvider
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
                if key != CONTRACT_SOURCE:
                    sources[key] = await _runtime_dropdown_candidate_source(provider, key, project_ids=project_ids)
            try:
                contracts = await _runtime_contract_candidate_payload(provider, project_ids=project_ids)
            except Exception:
                contracts = {}  # Same visible unavailable contract picker as the single-project reader.
            return {"sources": sources, "contracts": contracts}

        return asyncio.run(load())

    return await _build_with_transaction_reader(cur, build)


def publication_project_candidates(inputs, project_id):
    from costflow.services.cloud_dropdown_candidates import CONTRACT_SOURCE

    from .contract_candidates import contract_candidate_catalog

    return {**inputs["sources"], CONTRACT_SOURCE: contract_candidate_catalog(inputs["contracts"], project_ids=(project_id,))}


async def prepare_project_facts(cur, *, org_id, project_id, financial_values, source_coverage, financial_changed=True,
                                candidate_inputs=None):
    """Read one protected scope and prepare its bytes without a global counter lock."""
    from .analysis_projections import _load_cost_scope, _metadata
    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import _build_with_transaction_reader, read_contract_links
    from .runtime_snapshot_builder import _runtime_dropdown_candidate_sources
    from .widget_projections import payment_fact_payload

    # Financial values are already calculated by prepare_project_rollup. The
    # final global output number is bound later without repeating any formulas.
    financial_rows = [{"project_id": project_id, "values": financial_values, "output_revision": 1}]

    def build(fetchall):
        metadata = _metadata(fetchall, org_id=org_id, view_key="cost_code", project_ids=(project_id,),
                             prepared_project_revision=1)
        scope = _load_cost_scope(fetchall, org_id=org_id, project_ids=(project_id,), metadata=metadata,
                                 prepared_financial_rows=financial_rows)
        masters = list(fetchall(
            "select vendor_id,vendor_number,vendor_name,scope_of_work,scope_cost_codes,is_supplemental,retirement_notes,revision "
            "from cloud_vendor_master where org_id=%s and vendor_id=any(%s::text[]) and coalesce(is_deleted,0)=0",
            (org_id, sorted({str(row["vendor_id"]) for row in scope["flows"] if row.get("vendor_id")}))))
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
                                                                      prepared_financial_rows=financial_rows),
                                   contract_links=links, authority=authority,
                                   presentation_context={"native": native, "candidate_sources": candidates})
        flow_identity = provider.scope_status_flow_identity(scope_key=project_id, authorized_project_ids=(project_id,))
        return {"facts": facts, "flow_identity": flow_identity, "financial_changed": financial_changed}

    if not isinstance(source_coverage, dict) or source_coverage.get("complete") is not True:
        counts = dict((source_coverage or {}).get("missing_counts") or {})
        detail = ", ".join(f"{key}={int(value)}" for key, value in sorted(counts.items()))
        raise ReadModelUnavailable("project facts require complete source coverage" + (": " + detail if detail else ""))
    return await _build_with_transaction_reader(cur, build)


async def prepare_project_candidates(cur, *, org_id, project_id, candidate_inputs=None):
    """Refresh shared dropdowns without reading or recalculating project costs."""
    from costflow.services.project_facts import unpack_project_facts

    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import _build_with_transaction_reader
    from .runtime_snapshot_builder import _runtime_dropdown_candidate_sources

    await cur.execute("select snapshot.payload,snapshot.content_hash,"
                      "coalesce(coverage.job_ids,snapshot.included_terminal_jobs) as covered_jobs "
                      "from business_project_analysis_heads head join business_project_runtime_snapshots snapshot "
                      "on snapshot.org_id=head.org_id and snapshot.project_id=head.project_id and snapshot.revision=head.revision "
                      "left join business_project_terminal_coverage coverage on coverage.org_id=snapshot.org_id "
                      "and coverage.content_hash=snapshot.terminal_coverage_hash "
                      "where head.org_id=%s and head.project_id=%s and snapshot.view_key='project_facts'",
                      (org_id, project_id))
    previous = await cur.fetchone()
    if previous is None:
        raise ReadModelUnavailable("candidate publication requires a prior complete fact bundle")

    def build(fetchall):
        facts = deepcopy(previous["payload"])
        scope = unpack_project_facts(facts, expected_hash=previous["content_hash"], expected_org_id=org_id,
                                     expected_project_id=project_id)
        provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall, query_runner_trust_jsonb=True)
        candidates = (publication_project_candidates(candidate_inputs, project_id) if candidate_inputs is not None else
                      asyncio.run(_runtime_dropdown_candidate_sources(provider, view_key="cost_code", project_ids=(project_id,))))
        native = facts["presentation_context"]["native"]
        scope["project_master_rows"] = list(fetchall(
            "select project_id,project_number,project_name,raw_json from cloud_project_master "
            "where org_id=%s and coalesce(is_deleted,0)=0 order by project_id", (org_id,)))
        facts["scope"]["project_master_rows"] = scope["project_master_rows"]
        facts["presentation_context"]["candidate_sources"] = candidates
        facts["authority"] = _authority(scope, native=native, masters=facts["supplier_masters"], candidates=candidates)
        status = native["scope_status_summary"]
        identity = {"scope_key": project_id, "authorized_project_ids": [project_id],
                    "flow_projection_revision": status["flow_projection_revision"], "flow_count": status["flow_count"]}
        return {"facts": facts, "flow_identity": identity, "financial_changed": False,
                "included_terminal_jobs": list(previous["covered_jobs"])}

    return await _build_with_transaction_reader(cur, build)


def bind_project_facts(prepared, *, revision):
    """Bind the committed financial counter; no source scans or business calculation."""
    from .runtime_snapshots import attach_financial_contract

    if isinstance(prepared, bytes):
        prepared = json.loads(gzip.decompress(prepared))
    facts = deepcopy(prepared["facts"])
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
        flow_identity={**prepared["flow_identity"], "flow_projection_revision": str(revision)}, financial_contract=financial)
    facts["presentation_context"]["native"] = native
    digest = project_facts_content_hash(facts)
    manifest = {"projection_revision": str(revision), "generated_at": str(native["generated_at"]),
                "schema_version": facts["schema_version"], "state": "ready", "missing_requirements": [],
                "presentation_contract_version": PRESENTATION_CONTRACT_VERSION,
                "total_count": len(facts["leaves"])}
    return facts, digest, manifest, encode_published_payload(facts), prepared.get("included_terminal_jobs")
