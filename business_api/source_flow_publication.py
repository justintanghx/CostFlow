"""Build source FLOW patches from admitted transaction-owned inputs."""

import json
from decimal import Decimal

from costflow.services.cloud_dropdown_candidates import bind_contract_candidates
from costflow.services.flow_bucket_hash import _hash
from costflow.services.scope_status_summary import (
    build_flow_only_status_summary,
    build_scope_status_summary,
)

from .postgres_read_models import PostgresReadModelProvider, _flow_rollup
from .project_analysis_outputs import _build_with_transaction_reader
from .read_models import ReadModelUnavailable
from .runtime_snapshot_builder import read_transaction_flow_candidates


async def persist_source_flow_scopes(cur, *, admitted, changes, contexts, operation_id):
    """Persist admitted scope patches in the caller's eventual outbox transaction.

    No commits or notifications occur here. The caller must roll back every head
    and digest write if any scope or outbox operation fails. Inputs/head locks
    obtained by lock_source_flow_baselines must remain held throughout this call.
    """
    from .flow_content_publication import (
        FlowContentRead,
        _read_inputs,
        persist_flow_content_patch,
        prepare_flow_content_patch,
    )

    prepared = []
    for read, root, _head in admitted:
        delta = changes[read.scope.scope_hash]
        context = contexts[read.scope.scope_hash]
        patch = await prepare_flow_content_patch(cur, scope=read.scope, expected_root=root,
            target_context=context["context"], event_sequence=None,
            before_rows=delta["before_rows"], upserts=delta["upserts"], deletes=delta["deletes"])
        prepared.append((read, patch, delta, context))
    patches = []
    for read, patch, delta, context in prepared:
        receipt = await persist_flow_content_patch(cur, patch, operation_id=operation_id)
        current = FlowContentRead(read.scope, read.event_scope_keys, read.event_sequence,
            await _read_inputs(cur, read.scope, read.event_scope_keys), context["generation_hash"])
        await cur.execute("update business_flow_content_heads set data_input_hash=%s "
            "where org_id=%s and scope_hash=%s and manifest->>'root'=%s and last_operation_id=%s",
            (current.data_input_hash, read.scope.org_id, read.scope.scope_hash, receipt["target_root"], operation_id))
        if cur.rowcount != 1:
            raise ReadModelUnavailable("source FLOW data fence lost its committed root")
        receipt["rows_written"] += cur.rowcount
        patches.append({"schema_version": "source_flow_scope_patch.v1", "scope_key": read.scope.scope_key,
            "project_ids": list(read.scope.project_ids), "receipt": receipt, "target_context": patch.target_context,
            "upserts": delta["upserts"], "deletes": delta["deletes"],
            "candidate_sources": context["candidate_sources"], "source_projection_coverage": context["source_projection_coverage"]})
    return patches


async def prepare_source_flow_contexts(cur, *, admitted, changes):
    """Prepare small metadata; caller retains source/head fences until publication."""
    if not admitted:
        return {}
    org_id = admitted[0][0].scope.org_id
    selections = {}
    for read, _, head in admitted:
        if read.scope.org_id != org_id:
            raise ValueError("source FLOW context spans organizations")
        summary = head["edit_context"]["payload_metadata"]["presentation"]["metadata"]["scope_status_summary"]
        selections[read.scope.scope_hash] = tuple(summary["scope"]["authorized_project_ids"])
    candidates = await read_transaction_flow_candidates(cur, org_id=org_id,
        project_scopes=tuple(sorted(set(selections.values()))))
    await cur.execute("select output_revision,created_at from business_flow_projection_outputs order by output_revision desc limit 1")
    output = await cur.fetchone()
    if output is None:
        raise ReadModelUnavailable("source FLOW output is unavailable")
    revision = str(output["output_revision"])
    facts = {}
    result = {}
    for read, _, head in admitted:
        scope = read.scope
        selected = scope.project_ids or ((scope.scope_key,) if scope.scope_key != "__org__" else ())
        key = (scope.scope_key, selected)
        if key not in facts:
            def build(fetchall, scope=scope, selected=selected):
                provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall, query_runner_trust_jsonb=True)
                try:
                    financial = provider.financial_summary(project_ids=selected, scope_key=scope.scope_key)
                except ReadModelUnavailable:
                    financial = None
                try:
                    generation = provider.require_runtime_project_inputs({"scope_key": scope.scope_key, "project_ids": selected})
                except ReadModelUnavailable:
                    generation = None
                rollups = [_flow_rollup(row) for row in provider._flow_rollup_rows(selected or None)]
                coverage = (provider.project_input_coverage(project_ids=selected) if selected else provider.source_projection_coverage())
                if coverage.get("complete") is not True:
                    raise ReadModelUnavailable("source FLOW input coverage is incomplete")
                return financial, generation, rollups, coverage
            facts[key] = await _build_with_transaction_reader(cur, build)
        financial, generation, rollups, coverage = facts[key]
        context = head["edit_context"]
        metadata = context["payload_metadata"]
        presentation = metadata["presentation"]
        details = presentation["metadata"]
        change = changes[scope.scope_hash]
        before, after = change["source_totals_before"], change["source_totals_after"]
        summary = details["scope_status_summary"]
        identity = {**summary["scope"], "flow_count": summary["flow_count"] + after["flow_count"] - before["flow_count"],
            "flow_projection_revision": revision}
        updated_summary = (build_flow_only_status_summary(scope_key=scope.scope_key,
            authorized_project_ids=selections[scope.scope_hash], flow_identity=identity) if financial is None else
            build_scope_status_summary(scope_key=scope.scope_key, authorized_project_ids=selections[scope.scope_hash],
                flow_identity=identity, financial_contract=financial))
        footer = details["authoritative_footer"]
        values = {key: float(Decimal(str(footer["values"][key])) + Decimal(str(after["values"][key]))
            - Decimal(str(before["values"][key]))) for key in ("flow_amount", "split_amount")}
        target_details = {**details, "rollups": rollups, "scope_status_summary": updated_summary,
            "authoritative_footer": {**footer, "values": values}}
        if financial is None:
            target_details.pop("financial_contract", None)
        else:
            target_details["financial_contract"] = financial
        sources = dict(candidates[selections[scope.scope_hash]])
        bind_contract_candidates([{"recognized_project_id": row["recognized_project_id"]} for row in rollups],
            sources, allocation_lines=True)
        refs = {key: value for key, value in metadata["shared_refs"].items()
            if json.loads(key)[0] != "candidate_sources"}
        refs.update({json.dumps(["candidate_sources", key], ensure_ascii=False, separators=(",", ":")): _hash(value)
            for key, value in sources.items()})
        refs['["presentation","metadata","source_projection_coverage"]'] = _hash(coverage)
        target = {**context, "revision": revision, "payload_metadata": {**metadata,
            "generated_at": output["created_at"].isoformat(), "projection_revision": revision, "shared_refs": refs,
            "presentation": {**presentation, "metadata": target_details}}}
        result[scope.scope_hash] = {"context": target, "candidate_sources": sources,
            "source_projection_coverage": coverage, "generation_hash": _hash(generation)}
    return result
