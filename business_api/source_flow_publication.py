"""Build source FLOW patches from admitted transaction-owned inputs."""

import json
import os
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


async def finish_ready_source_flows(connection, *, target_job_ids=(), limit=8):
    """Recover ready imports after compute commits, using existing task metadata."""
    if os.environ.get("BUSINESS_SOURCE_FLOW_DELTAS", "").strip().lower() not in {"1", "true", "yes"}:
        return ()
    async with connection.transaction():
        async with connection.cursor() as cur:
            await cur.execute("select to_regclass('business_source_flow_preparations') is not null as supported")
            if not (await cur.fetchone())["supported"]:
                return ()
            await cur.execute("""select saved.org_id,saved.operation_id,saved.audit_id,job.job_id
                from business_source_flow_preparations saved join business_compute_jobs job
                  on job.operation_id=saved.operation_id and job.audit_id=saved.audit_id
                where job.job_type='recalculate_project_rollups' and job.status='succeeded'
                  and (job.output_detail->'source_flow_finalization' is null or
                    (job.output_detail->'source_flow_finalization'->>'status'='retry'
                     and (job.output_detail->'source_flow_finalization'->>'retry_at')::timestamptz<=clock_timestamp()))
                  and (cardinality(%s::text[])=0 or exists(select 1 from business_compute_jobs target
                    where target.job_id=any(%s::text[]) and target.operation_id=saved.operation_id))
                  and (select count(*) from business_compute_jobs stage where stage.operation_id=saved.operation_id
                    and stage.job_type=any(%s::text[]) and stage.status='succeeded')=5
                order by saved.created_at,saved.operation_id limit %s""",
                (list(target_job_ids), list(target_job_ids), ["fingerprint_source_rows", "rebuild_split_rows",
                 "rebuild_vendor_resolution", "recalculate_supplier_rollups", "recalculate_project_rollups"], max(1, min(limit, 32))))
            ready = await cur.fetchall()
    results = []
    for operation in ready:
        try:
            async with connection.transaction():
                async with connection.cursor() as cur:
                    result = await finalize_source_flow(cur, org_id=operation["org_id"],
                        operation_id=operation["operation_id"], audit_id=operation["audit_id"])
                    from psycopg.types.json import Jsonb

                    await cur.execute("update business_compute_jobs set output_detail=output_detail || "
                        "jsonb_build_object('source_flow_finalization',%s::jsonb) where job_id=%s and status='succeeded'",
                        (Jsonb(result), operation["job_id"]))
                    if cur.rowcount != 1:
                        raise ReadModelUnavailable("source FLOW finalization task changed")
            results.append(result)
        except Exception as exc:
            # The compute result is already committed. Preserve it and leave a
            # bounded, durable retry instead of relabelling that work as failed.
            async with connection.transaction():
                async with connection.cursor() as cur:
                    await cur.execute("update business_compute_jobs set output_detail=output_detail || "
                        "jsonb_build_object('source_flow_finalization',jsonb_build_object('status','retry',"
                        "'retry_at',clock_timestamp()+interval '30 seconds','error_type',%s::text)) "
                        "where job_id=%s and status='succeeded'", (type(exc).__name__, operation["job_id"]))
            print(json.dumps({"event": "source_flow_finalization", "status": "retry", "error_type": type(exc).__name__}), flush=True)
            results.append({"status": "retry", "event_sequences": ()})
    return tuple(results)


async def finalize_source_flow(cur, *, org_id, operation_id, audit_id):
    """Finish or recover one import in a fresh caller-owned transaction.

    Unadmitted work is explicitly distinct from a published result. This does
    not commit, silently rebuild a full view, or retire the preparation.
    """
    from .dependency_scopes import DependencyScope, acquire_scope
    from .source_flow_preparation import (
        load_source_flow_preparation,
        lock_source_flow_baselines,
        read_source_flow_row_changes,
    )

    await acquire_scope(cur, DependencyScope(org_id=org_id, global_write=True), write=False)
    preparation = await load_source_flow_preparation(cur, org_id=org_id, operation_id=operation_id, audit_id=audit_id)
    if preparation is None:
        return {"status": "missing_preparation", "event_sequences": ()}
    await cur.execute("select event.event_sequence,event.event_id,event.scope_key,event.revision,event.authoritative_result,event.content_hash,"
        "event.audit_id,event.diagnostics_id,event.entity_type,event.entity_id,event.field_key,event.revision_scope,"
        "event.actor_id,event.actor_display_name,event.is_deleted,audit.user_id as expected_actor "
        "from business_change_events event join business_mutations audit on audit.audit_id=%s "
        "where event.org_id=%s and event.operation_id=%s and event.operation='source_flow_published' "
        "order by event.event_sequence", (audit_id, org_id, operation_id))
    events = await cur.fetchall()
    if events:
        bindings = {item["scope_hash"]: item["identity"] for item in preparation["scopes"]}
        scopes, declared = set(), None
        try:
            for event in events:
                body = event["authoritative_result"]
                delta = body["source_flow_delta"]
                patch, = delta["patches"]
                receipt = patch["receipt"]
                scope_hash = receipt["scope_hash"]
                identity = bindings[scope_hash]
                expected_id = "source-flow:" + _hash({"org_id": org_id, "operation_id": operation_id, "scope_hash": scope_hash})
                scope_set = delta["publication_scope_hashes"]
                if (event["content_hash"] != _hash(body) or delta["preparation_hash"] != _hash(preparation)
                        or delta["schema_version"] != "source_flow_delta.v1" or event["event_id"] != expected_id
                        or receipt["operation_id"] != operation_id or scope_hash in scopes
                        or event["scope_key"] != identity["scope_key"] or patch["scope_key"] != identity["scope_key"]
                        or patch["project_ids"] != identity["project_ids"] or str(event["revision"]) != receipt["target_revision"]
                        or event["audit_id"] != expected_id or event["diagnostics_id"] != expected_id
                        or event["entity_type"] != "source_rows" or event["entity_id"] != preparation["source_records"][0][0]
                        or event["field_key"] != "" or event["revision_scope"] != "collection" or event["is_deleted"] is not False
                        or event["actor_id"] != event["expected_actor"] or event["actor_display_name"] != event["expected_actor"]
                        or not isinstance(scope_set, list) or scope_set != sorted(set(scope_set))
                        or declared is not None and scope_set != declared):
                    raise ValueError("event identity")
                declared = scope_set
                scopes.add(scope_hash)
            if sorted(scopes) != declared:
                raise ValueError("incomplete event set")
        except (KeyError, TypeError, ValueError) as exc:
            raise ReadModelUnavailable("source FLOW recovery event set is invalid") from exc
        return {"status": "published", "event_sequences": tuple(event["event_sequence"] for event in events)}
    admitted = await lock_source_flow_baselines(cur, preparation=preparation)
    if not admitted:
        return {"status": "not_admitted", "event_sequences": ()}
    changes = await read_source_flow_row_changes(cur, preparation=preparation)
    contexts = await prepare_source_flow_contexts(cur, admitted=admitted, changes=changes)
    patches = await persist_source_flow_scopes(cur, admitted=admitted, changes=changes, contexts=contexts, operation_id=operation_id)
    sequences = await append_source_flow_events(cur, preparation=preparation, patches=patches)
    return {"status": "published", "event_sequences": sequences}


async def append_source_flow_events(cur, *, preparation, patches):
    """Append replayable scope events in the same transaction as their heads."""
    from psycopg.types.json import Jsonb

    await cur.execute("select saved.content_hash,audit.user_id,audit.audit_id from business_source_flow_preparations saved "
        "join business_mutations audit on audit.audit_id=saved.audit_id and audit.operation_id=saved.operation_id "
        "where saved.org_id=%s and saved.operation_id=%s", (preparation["org_id"], preparation["operation_id"]))
    saved = await cur.fetchone()
    if saved is None or saved["content_hash"] != _hash(preparation):
        raise ReadModelUnavailable("source FLOW event preparation is unavailable")
    sequences = []
    published_scopes = sorted(patch["receipt"]["scope_hash"] for patch in patches)
    if len(set(published_scopes)) != len(published_scopes):
        raise ValueError("source FLOW event scopes are duplicated")
    bindings = {binding["scope_hash"]: binding["identity"] for binding in preparation["scopes"]}
    for patch in patches:
        receipt = patch["receipt"]
        identity = bindings.get(receipt["scope_hash"])
        if (receipt["operation_id"] != preparation["operation_id"] or identity is None
                or patch["scope_key"] != identity["scope_key"] or patch["project_ids"] != identity["project_ids"]):
            raise ValueError("source FLOW event operation differs")
        identity = {"org_id": preparation["org_id"], "operation_id": preparation["operation_id"],
            "scope_hash": receipt["scope_hash"]}
        event_id = "source-flow:" + _hash(identity)
        body = {"source_flow_delta": {"schema_version": "source_flow_delta.v1",
            "preparation_hash": saved["content_hash"], "publication_scope_hashes": published_scopes, "patches": [patch]}}
        digest = _hash(body)
        await cur.execute("select manifest->>'root' as root,last_operation_id from business_flow_content_heads "
            "where org_id=%s and scope_hash=%s", (preparation["org_id"], receipt["scope_hash"]))
        head = await cur.fetchone()
        if not head or head["root"] != receipt["target_root"] or head["last_operation_id"] != preparation["operation_id"]:
            raise ReadModelUnavailable("source FLOW event has no committed candidate head")
        await cur.execute("insert into business_change_events(event_id,org_id,scope_key,audit_id,operation_id,diagnostics_id,"
            "operation,entity_type,entity_id,field_key,revision_scope,revision,actor_id,actor_display_name,"
            "authoritative_result,content_hash,is_deleted) values(%s,%s,%s,%s,%s,%s,"
            "'source_flow_published','source_rows',%s,'','collection',%s,%s,%s,%s,%s,false) "
            "on conflict(event_id) do nothing returning event_sequence",
            (event_id, preparation["org_id"], patch["scope_key"], event_id, preparation["operation_id"], event_id,
             preparation["source_records"][0][0], int(receipt["target_revision"]), saved["user_id"], saved["user_id"],
             Jsonb(body), digest))
        inserted = await cur.fetchone()
        if inserted is None:
            await cur.execute("select event_sequence,org_id,scope_key,operation_id,authoritative_result,content_hash,"
                "audit_id,diagnostics_id,operation,entity_type,entity_id,field_key,revision_scope,revision,actor_id,actor_display_name,is_deleted "
                "from business_change_events where event_id=%s", (event_id,))
            existing = await cur.fetchone()
            if (existing is None or existing["org_id"] != preparation["org_id"] or existing["scope_key"] != patch["scope_key"]
                    or existing["operation_id"] != preparation["operation_id"] or existing["authoritative_result"] != body
                    or existing["content_hash"] != digest or existing["audit_id"] != event_id or existing["diagnostics_id"] != event_id
                    or existing["operation"] != "source_flow_published" or existing["entity_type"] != "source_rows"
                    or existing["entity_id"] != preparation["source_records"][0][0] or existing["field_key"] != ""
                    or existing["revision_scope"] != "collection" or existing["revision"] != int(receipt["target_revision"])
                    or existing["actor_id"] != saved["user_id"] or existing["actor_display_name"] != saved["user_id"]
                    or existing["is_deleted"] is not False):
                raise ReadModelUnavailable("source FLOW event replay differs")
            sequences.append(existing["event_sequence"])
        else:
            sequences.append(inserted["event_sequence"])
            await cur.execute("select pg_notify('costflow_business_events',%s)", (str(inserted["event_sequence"]),))
    return tuple(sequences)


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
        patches.append({"schema_version": "source_flow_scope_patch.v2", "scope_key": read.scope.scope_key,
            "project_ids": list(read.scope.project_ids), "receipt": receipt, "target_context": patch.target_context,
            "upserts": delta["upserts"], "deletes": delta["deletes"],
            "candidate_sources": context["candidate_sources"], "source_projection_coverage": context["source_projection_coverage"],
            "authority_evidence": context["authority_evidence"]})
    return patches


def _replace_source_flow_rollups(previous, current, affected_projects):
    """Retain admitted peer summaries and replace complete affected groups."""
    affected = set(affected_projects)
    merged = {row["recognized_project_id"]: row for row in previous
              if row["recognized_project_id"] not in affected}
    if len({row["recognized_project_id"] for row in previous}) != len(previous):
        raise ReadModelUnavailable("source FLOW baseline rollups have duplicate projects")
    seen = set()
    for row in current:
        project = row["recognized_project_id"]
        if project not in affected or project in seen:
            raise ReadModelUnavailable("source FLOW refreshed rollups differ from affected projects")
        seen.add(project)
        merged[project] = row
    return [merged[project] for project in sorted(merged)]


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
        change = changes[scope.scope_hash]
        previous_rollups = head["edit_context"]["payload_metadata"]["presentation"]["metadata"].get("rollups")
        affected_projects = change.get("rollup_project_ids") if isinstance(previous_rollups, list) else None
        rollup_selection = tuple(affected_projects) if affected_projects is not None else selected or None
        key = (scope.scope_key, selected, rollup_selection)
        if key not in facts:
            def build(fetchall, scope=scope, selected=selected, rollup_selection=rollup_selection):
                provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall, query_runner_trust_jsonb=True)
                try:
                    financial = provider.financial_summary(project_ids=selected, scope_key=scope.scope_key)
                except ReadModelUnavailable:
                    financial = None
                try:
                    generation = provider.require_runtime_project_inputs({"view_key": "flow", "scope_key": scope.scope_key,
                                                                         "project_ids": selected})
                except ReadModelUnavailable:
                    generation = None
                rollups = ([_flow_rollup(row) for row in provider._flow_rollup_rows(rollup_selection)]
                           if rollup_selection != () else [])
                coverage = (provider.project_input_coverage(project_ids=selected) if selected else provider.source_projection_coverage())
                if coverage.get("complete") is not True:
                    raise ReadModelUnavailable("source FLOW input coverage is incomplete")
                return financial, generation, rollups, coverage
            facts[key] = await _build_with_transaction_reader(cur, build, disable_jit=not selected)
        financial, generation, rollups, coverage = facts[key]
        if affected_projects is not None:
            rollups = _replace_source_flow_rollups(previous_rollups, rollups, affected_projects)
            # Match the full reader's database collation, including project
            # identities whose order differs from Python's Unicode ordering.
            await cur.execute("select project_id from unnest(%s::text[]) as projects(project_id) order by project_id",
                ([row["recognized_project_id"] for row in rollups],))
            by_project = {row["recognized_project_id"]: row for row in rollups}
            rollups = [by_project[row["project_id"]] for row in await cur.fetchall()]
        context = head["edit_context"]
        metadata = context["payload_metadata"]
        presentation = metadata["presentation"]
        details = presentation["metadata"]
        previous_keys = {row["row_key"] for row in change["before_rows"]}
        target_count = metadata["total_count"] - len(change["deletes"]) + sum(
            row["row_key"] not in previous_keys for row in change["upserts"])
        if target_count < 0:
            raise ReadModelUnavailable("source FLOW target row count is invalid")
        evidence = {"source_complete": True, "empty_query_complete": target_count == 0}
        count_projects = selected or selections[scope.scope_hash]
        if count_projects:
            # Match the complete reader's leaf domain inside the same source
            # publication fence; counts are authority, not inferred UI state.
            await cur.execute("select recognized_project_id,count(*) as row_count "
                "from business_flow_projection_leaf_rows where org_id=%s and is_leaf=true "
                "and recognized_project_id=any(%s) group by recognized_project_id", (org_id, list(count_projects)))
            counts = {project: 0 for project in count_projects}
            counts.update({row["recognized_project_id"]: int(row["row_count"]) for row in await cur.fetchall()})
            # Unfiltered organization FLOW also includes unrecognized rows;
            # its project count map has the full reader's catalog domain.
            if selected and sum(counts.values()) != target_count:
                raise ReadModelUnavailable("source FLOW project row counts differ from the target rows")
            evidence["project_row_counts"] = counts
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
        refs['["presentation","authority_evidence"]'] = _hash(evidence)
        target = {**context, "revision": revision, "payload_metadata": {**metadata,
            "generated_at": output["created_at"].isoformat(), "projection_revision": revision, "shared_refs": refs,
            "presentation": {**presentation, "metadata": target_details}}}
        result[scope.scope_hash] = {"context": target, "candidate_sources": sources,
            "source_projection_coverage": coverage, "authority_evidence": evidence, "generation_hash": _hash(generation)}
    return result
