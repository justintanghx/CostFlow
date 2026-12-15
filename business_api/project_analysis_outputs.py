"""Publish project analysis once, then read bounded pages of that generation."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event

from costflow.services.project_fact_views import (
    build_subject_supplier_rows as build_subject_supplier_rows,
)

from .change_events import canonical_content_hash
from .project_grouping import capture_transaction_project_directory, project_directory_sql
from .read_models import InvalidReadModelCursor, ReadModelUnavailable

# v9 publishes one canonical fact bundle; desktop views are built locally.
SCHEMA_VERSION = "project_analysis.v9"
PROJECT_ANALYSIS_VIEWS = frozenset({"cost_code", "fee_category", "supplier", "payment", "cost_summary_detail"})
PAYMENT_VARIANTS = ("month", "week", "half_month", "quarter")


@dataclass(frozen=True)
class MaterializedProjectFactsResult:
    output_revision: int
    row_count: int
    target_key: str
    input_hash: str
    superseded: bool = False


@dataclass(frozen=True)
class PreparedFinancialPublication:
    snapshot: object
    financial: object
    publication: dict
    source_coverage: dict
    candidate_inputs_hash: str
    retained_bytes: int = 0


@dataclass(frozen=True)
class PreparedProjectMaterialization:
    snapshot: object
    org_id: str
    project_id: str
    revision: int
    target_key: str
    input_hash: str
    publication: dict | None = None
    bound: tuple | None = None
    existing: dict | None = None
    superseded: bool = False
    retained_bytes: int = 0
    display_revision: int = 0


def _serialized_preparation_bytes(value):
    # Account retained serialized representations, including decoded facts;
    # compressed size alone does not bound a highly compressible prepared tree.
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8"))


async def prepare_deferred_publication(cur, job):
    """Prepare one deferred job inside the runner's unlocked RR transaction."""
    from .compute_projection_jobs import _project_publication_inputs_ready
    from .deferred_project_publication import MATERIALIZE_PROJECT_FACTS_JOB
    from .project_publication_inputs import (
        ProjectPublicationInputsChanged,
        capture_project_publication_snapshot,
    )

    demand = job.get("job_type") == MATERIALIZE_PROJECT_FACTS_JOB
    snapshot = await capture_project_publication_snapshot(cur, job, write=not demand)
    effective = {**job, "project_ids": [] if snapshot.scope.global_write else list(snapshot.financial_project_ids)}
    if not await _project_publication_inputs_ready(cur, effective):
        raise ProjectPublicationInputsChanged("project publication awaits queued inputs")
    if demand:
        return await _prepare_project_materialization(cur, job, snapshot)
    if "unchanged_supplier_inputs" in (job.get("request_scope") or {}):
        from .vendor_repair_publication import prepare_unchanged_inputs
        return await prepare_unchanged_inputs(cur, job, snapshot)
    return await _prepare_financial_publication(cur, job, snapshot)


def _validated_manifest(value):
    if isinstance(value, dict) and "facts" in value:
        facts = value["facts"]
        if (value.get("views") != sorted(PROJECT_ANALYSIS_VIEWS)
                or type(value.get("display_revision", 0)) is not int or value.get("display_revision", 0) < 0
                or not isinstance(facts, dict) or len(str(facts.get("content_hash") or "")) != 64
                or type(facts.get("row_count")) is not int or facts["row_count"] < 0
                or canonical_content_hash({key: item for key, item in value.items() if key != "content_hash"}) != value.get("content_hash")):
            raise ReadModelUnavailable("published project facts manifest is incomplete")
        return value
    if not isinstance(value, dict) or not isinstance(value.get("views"), dict):
        raise ReadModelUnavailable("published project analysis manifest is malformed")
    if canonical_content_hash({key: item for key, item in value.items() if key != "content_hash"}) != value.get("content_hash"):
        raise ReadModelUnavailable("published project analysis manifest hash mismatch")
    expected = {"cost_code", "fee_category", "supplier", "cost_summary_detail", *(f"payment:{item}" for item in PAYMENT_VARIANTS)}
    if set(value["views"]) != expected or any(
        not isinstance(item, dict) or type(item.get("row_count")) is not int or item["row_count"] < 0
        for item in value["views"].values()
    ):
        raise ReadModelUnavailable("published project analysis manifest is incomplete")
    return value


async def _build_with_transaction_reader(cur, build: Callable, *, disable_jit: bool = False):
    """Reuse the domain's synchronous readers on this job's transaction.

    Queries run on the owning event loop, in order; pure presentation building
    runs off that loop. Cancellation drains the builder before its connection
    can roll back or be returned to the pool.
    """
    if disable_jit:
        # Coverage reads are latency-bound: compiling their many expressions
        # costs more than execution. Concurrent whole-org FLOW checks can also
        # exhaust the database container's shared memory on parallel hashes.
        # Keep this check serial. Restore both settings on success, or via the
        # savepoint on SQL failure/cancellation without masking the exception.
        async with cur.connection.transaction():
            await cur.execute("select current_setting('jit') as jit, "
                              "current_setting('max_parallel_workers_per_gather') as workers")
            previous = await cur.fetchone()
            await cur.execute("select set_config('jit','off',true), "
                              "set_config('max_parallel_workers_per_gather','0',true)")
            result = await _build_with_transaction_reader(cur, build)
            await cur.execute("select set_config('jit',%s,true), "
                              "set_config('max_parallel_workers_per_gather',%s,true)",
                              (previous["jit"], previous["workers"]))
            return result

    loop = asyncio.get_running_loop()
    cancelled = Event()
    query_lock = asyncio.Lock()

    async def query(sql, params):
        async with query_lock:
            await cur.execute(sql, params)
            return [dict(row) for row in await cur.fetchall()]

    def fetchall(sql, params):
        if cancelled.is_set():
            raise ReadModelUnavailable("analysis publication cancelled")
        return asyncio.run_coroutine_threadsafe(query(sql, params), loop).result()

    task = asyncio.create_task(asyncio.to_thread(build, fetchall))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        cancelled.set()
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()  # Consume a cancelled builder's failure after draining.
        raise


def read_contract_links(fetchall, *, org_id, project_ids):
    projects = tuple(sorted({str(item).strip() for item in project_ids if str(item).strip()}))
    rows = fetchall("""select contract.id as contract_id,contract.contract_name,
        contract.preview_url,contract.download_url,contract.raw_json,
        coalesce(version.revision,contract.revision,0) as revision
        from cloud_contract_ledger contract
        left join business_revisions version on version.entity_key='contract_ledger:' || contract.id
        where contract.org_id=%s and coalesce(contract.is_deleted,0)=0
          and (contract.project_id=any(%s::text[]) or exists(
            select 1 from cloud_contract_ledger_lines line where line.org_id=contract.org_id
              and line.contract_id=contract.id and coalesce(line.is_deleted,0)=0
              and line.project_id=any(%s::text[]))) order by contract.id""",
        (org_id, list(projects), list(projects))) if projects else []
    items = [{key: (int(row.get(key) or 0) if key == "revision" else str(row.get(key) or ""))
              for key in ("contract_id", "contract_name", "preview_url", "download_url", "revision")}
             for row in rows if row.get("contract_id")]
    from costflow.services.contract_source_links import contract_source_record_url
    from costflow.services.contract_source_records import source_contract_packet_from_raw
    for item, row in zip(items, (row for row in rows if row.get("contract_id")), strict=True):
        item["source_record_url"] = contract_source_record_url(row.get("raw_json"), item["contract_id"])
        try:
            packet = source_contract_packet_from_raw(row.get("raw_json"))
            item["has_source_proposals"] = bool(packet and packet.get("display", {}).get("proposals"))
        except (ValueError, TypeError, AttributeError):
            item["has_source_proposals"] = False
    identity = {"schema_version": "contract_links.v1", "project_ids": list(projects), "items": items}
    return {**identity, "revision": canonical_content_hash(identity)[:24]}


async def rebuild_project_analysis(cur, job):
    """Publish protected project facts in one atomic, bounded transaction."""
    from .analysis_projections import _metadata
    from .deferred_project_publication import DEFERRED_PUBLICATION_MODE
    from .dependency_scopes import (
        candidate_directory_hash,
        lock_projection_scope,
        validate_projection_scope,
    )
    from .ledger_comparison_refresh import refresh_ledger_comparisons
    from .postgres_read_models import PostgresReadModelProvider
    from .project_facts_publication import (
        MAX_PREPARED_BYTES,
        PreparedCandidateFacts,
        compact_prepared_facts,
        prepare_project_candidates,
        prepare_project_facts,
        prepare_publication_candidates,
    )
    from .project_rollup_jobs import prepare_project_rollup, publish_prepared_project_rollup
    from .project_runtime_outputs import load_publication_terminal_jobs

    if (job.get("request_scope") or {}).get("publication_mode") == DEFERRED_PUBLICATION_MODE:
        prepared = job.get("_deferred_prepared")
        from .vendor_repair_publication import UnchangedSupplierInputs, publish_unchanged_inputs
        if isinstance(prepared, UnchangedSupplierInputs):
            return await publish_unchanged_inputs(cur, job, prepared)
        if not isinstance(prepared, PreparedFinancialPublication):
            raise ReadModelUnavailable("financial publication requires a prepared input snapshot")
        return await _publish_project_financial_inputs(cur, job, job["_dependency_guard"], prepared)
    guard = await lock_projection_scope(cur, job)
    prepared_rollup = await prepare_project_rollup(cur, job)
    if prepared_rollup.replay is not None:
        return prepared_rollup.replay
    # Candidate directories are small shared dependencies protected by the
    # organization gate; unrelated project edits do not alter this identity.
    candidate_inputs_hash = await candidate_directory_hash(cur)
    ledger_projects = await refresh_ledger_comparisons(cur, job)
    active = sorted(set(prepared_rollup.values_by_project) | ledger_projects)
    candidate_projects = []
    if guard.scope.global_write:
        await cur.execute("select head.project_id from business_project_analysis_heads head "
                          f"join {project_directory_sql()} project on project.org_id=head.org_id and project.project_id=head.project_id "
                          "where head.org_id='local' and coalesce(project.is_deleted,0)=0 "
                          "and head.manifest->>'candidate_inputs_hash' is distinct from %s order by head.project_id",
                          (candidate_inputs_hash,))
        candidate_projects = [str(row["project_id"]) for row in await cur.fetchall()
                              if str(row["project_id"]) not in active]
    candidate_scopes = tuple(sorted(set(active) | set(candidate_projects)))
    candidate_inputs = (await prepare_publication_candidates(cur, org_id="local", project_ids=candidate_scopes)
                        if len(candidate_scopes) > 1 else None)
    prepared = {}
    shared = (candidate_inputs or {}).get("shared_subtrees", {})
    directory = (candidate_inputs or {}).get("directory")
    directory_gzip = (candidate_inputs or {}).get("directory_gzip")
    shared_bytes = sum(len(part) for _value, parts in shared.values() for part in parts)
    if directory is not None:
        shared_bytes += _serialized_preparation_bytes(directory) + len(directory_gzip)
    prepared_bytes = shared_bytes
    retained_shared = {id(shared)}
    retained_directories = {id(directory)}
    if prepared_bytes > MAX_PREPARED_BYTES:
        raise ReadModelUnavailable("project publication exceeds the bounded prepared-data capacity")

    # Only this locked global transaction owns and consumes the snapshot.
    # Scoped/default readers retain their original query path.
    transaction_directory = None
    if guard.scope.global_write and active:
        transaction_directory = await capture_transaction_project_directory(
            cur, max_bytes=MAX_PREPARED_BYTES - prepared_bytes)
        prepared_bytes += transaction_directory.retained_bytes

    async def retain(project_id, packet):
        nonlocal prepared_bytes
        compressed = await _build_with_transaction_reader(cur, lambda _fetchall: compact_prepared_facts(
            packet, directory=directory, shared_subtrees=shared, directory_gzip=directory_gzip))
        prepared_bytes += len(compressed)
        if isinstance(compressed, PreparedCandidateFacts) and id(compressed.shared_subtrees) not in retained_shared:
            retained_shared.add(id(compressed.shared_subtrees))
            prepared_bytes += sum(len(part) for _value, parts in compressed.shared_subtrees.values() for part in parts)
        if isinstance(compressed, PreparedCandidateFacts) and id(compressed.directory) not in retained_directories:
            retained_directories.add(id(compressed.directory))
            prepared_bytes += _serialized_preparation_bytes(compressed.directory)
        if prepared_bytes > MAX_PREPARED_BYTES:
            raise ReadModelUnavailable("project publication exceeds the bounded prepared-data capacity")
        prepared[project_id] = compressed

    def provider_for(fetchall):
        return PostgresReadModelProvider("", org_id="local", query_runner=fetchall, query_runner_trust_jsonb=True)
    coverage = await _build_with_transaction_reader(cur, lambda fetchall:
        provider_for(fetchall).project_input_coverage(
            project_ids=tuple(active), global_source_job_scan=guard.scope.global_write)) if active else None
    flow_identities = await _build_with_transaction_reader(cur, lambda fetchall:
        provider_for(fetchall).publication_flow_identities(project_ids=tuple(active))) if len(active) > 1 else None
    # Global work already owns the exclusive organization input gate. Freeze
    # its small prestate before publication, then stream its project packets.
    # Scoped work keeps preparing before the shared financial counter lock so
    # unrelated projects do not wait on that counter during preparation.
    prepared_inputs = {}
    for project_id in active:
        financial_values = prepared_rollup.values_by_project.get(project_id)
        fallback = None
        if financial_values is None:
            await cur.execute("select values from business_project_financial_current_read where org_id='local' and project_id=%s",
                              (project_id,))
            previous = await cur.fetchone()
            if previous is None:
                raise ReadModelUnavailable("ledger annotations have no published project financial facts")
            fallback = previous["values"]
            del previous
            financial_values = fallback
        if not guard.scope.global_write:
            await retain(project_id, await prepare_project_facts(cur, org_id="local", project_id=project_id,
                financial_values=financial_values, source_coverage=coverage,
                financial_changed=prepared_rollup.financial_changed, candidate_inputs=candidate_inputs,
                flow_identity=flow_identities[project_id] if flow_identities is not None else None))
            continue
        # _metadata observes the latest financial output's time. Ledger-only
        # fallback values can also change during a legacy version migration.
        metadata = await _build_with_transaction_reader(cur, lambda fetchall, project_id=project_id:
            _metadata(fetchall, org_id="local", view_key="cost_code", project_ids=(project_id,),
                      prepared_project_revision=1, transaction_directory=transaction_directory))
        retained = _serialized_preparation_bytes(metadata) + (_serialized_preparation_bytes(fallback) if fallback is not None else 0)
        prepared_bytes += retained
        if prepared_bytes > MAX_PREPARED_BYTES:
            raise ReadModelUnavailable("project publication exceeds the bounded prepared-data capacity")
        prepared_inputs[project_id] = (metadata, fallback, retained)
    await validate_projection_scope(cur, guard)
    result = await publish_prepared_project_rollup(cur, job, prepared_rollup)
    terminal_jobs = await load_publication_terminal_jobs(cur)
    # The same guarded transaction owns every source read and write. Global work
    # keeps one compact packet at a time; any later preparation/publication
    # failure still rolls back the financial head and all preceding projects.
    for project_id in active:
        if guard.scope.global_write:
            metadata, fallback, retained = prepared_inputs.pop(project_id)
            financial_values = prepared_rollup.values_by_project.get(project_id)
            if financial_values is None:
                financial_values = fallback
            await retain(project_id, await prepare_project_facts(cur, org_id="local", project_id=project_id,
                                                             financial_values=financial_values, source_coverage=coverage,
                                                             financial_changed=prepared_rollup.financial_changed,
                                                             candidate_inputs=candidate_inputs,
                                                              prepared_metadata=metadata,
                                                             transaction_directory=transaction_directory,
                                                             flow_identity=flow_identities[project_id] if flow_identities is not None else None))
        packet_bytes = len(prepared[project_id])
        await publish_project_analysis(cur, org_id="local", project_id=project_id, revision=result.output_revision,
                                       candidate_inputs_hash=candidate_inputs_hash, prepared=prepared.pop(project_id),
                                       ledger_comparison_input_hash=job.get("_ledger_comparison_input_hashes", {}).get(project_id),
                                       terminal_jobs=terminal_jobs, candidate_inputs=candidate_inputs)
        if guard.scope.global_write:
            prepared_bytes -= retained + packet_bytes
            del metadata, fallback, financial_values
    # Directory-only changes can touch every project. Retain one verified
    # existing packet at a time, not the sum of all historical fact bundles.
    # All writes still use this same guarded transaction: any later failure
    # rolls back the financial head and every candidate published before it.
    prepared.clear()
    prepared_bytes = shared_bytes
    for project_id in candidate_projects:
        await retain(project_id, await prepare_project_candidates(cur, org_id="local", project_id=project_id,
                                                                  candidate_inputs=candidate_inputs))
        await publish_project_analysis(cur, org_id="local", project_id=project_id, revision=result.output_revision,
                                       candidate_inputs_hash=candidate_inputs_hash, prepared=prepared.pop(project_id),
                                       ledger_comparison_input_hash=job.get("_ledger_comparison_input_hashes", {}).get(project_id),
                                       terminal_jobs=terminal_jobs, candidate_inputs=candidate_inputs)
        prepared_bytes = shared_bytes
        retained_shared = {id(shared)}
        retained_directories = {id(directory)}
    if guard.scope.global_write:
        await cur.execute("delete from business_project_analysis_heads head where org_id='local' and not exists("
                          f"select 1 from {project_directory_sql()} project where project.org_id=head.org_id "
                          "and project.project_id=head.project_id and coalesce(project.is_deleted,0)=0)")
        await cur.execute("delete from business_project_analysis_rows rows where org_id='local' and not exists("
                          "select 1 from business_project_analysis_heads head where head.org_id=rows.org_id and head.project_id=rows.project_id)")
    await validate_projection_scope(cur, guard)
    return result


async def _prepare_financial_publication(cur, job, snapshot):
    """Perform the costly financial/coverage reads without holding a writer gate."""
    from .project_rollup_jobs import prepare_project_rollup_inputs

    effective = {**job, "project_ids": (job.get("project_ids") or []) if snapshot.scope.global_write
                 else list(snapshot.financial_project_ids)}
    prepared = await prepare_project_rollup_inputs(cur, effective, full_scope=snapshot.scope.global_write)
    return await prepare_financial_publication_from_values(cur, snapshot, prepared)


async def prepare_financial_publication_from_values(cur, snapshot, prepared):
    """Bind already calculated financial values to the shared publication proof.

    Scalar edits and full preparation use the same coverage, identity, metadata
    and capacity checks. The caller must retain the protected input snapshot;
    this function neither acquires a writer guard nor commits a transaction.
    """
    from .dependency_scopes import candidate_directory_hash
    from .postgres_read_models import PostgresReadModelProvider
    from .project_facts_publication import MAX_PREPARED_BYTES
    from .project_publication_inputs import ProjectPublicationInputSnapshot
    from .project_rollup_jobs import PreparedProjectRollup

    if (not isinstance(snapshot, ProjectPublicationInputSnapshot) or not snapshot.write
            or not isinstance(prepared, PreparedProjectRollup)
            or not set(prepared.values_by_project) <= set(snapshot.financial_project_ids)
            or (not snapshot.scope.global_write and not prepared.project_ids
                and not prepared.copy_forward and prepared.replay is None)):
        raise ReadModelUnavailable("financial values exceed the protected publication scope")
    if prepared.replay is not None:
        retained_bytes = await _build_with_transaction_reader(cur, lambda _fetchall:
            _serialized_preparation_bytes(snapshot.retained_inputs()))
        if retained_bytes > MAX_PREPARED_BYTES:
            raise ReadModelUnavailable("financial preparation exceeds the bounded publication capacity")
        return PreparedFinancialPublication(snapshot, prepared, {}, {}, "", retained_bytes)
    projects = tuple(sorted(prepared.values_by_project))
    candidate_inputs_hash = await candidate_directory_hash(cur)

    def read_publication_inputs(fetchall):
        provider = PostgresReadModelProvider("", org_id="local", query_runner=fetchall,
                                            query_runner_trust_jsonb=True)
        coverage = provider.project_input_coverage(project_ids=projects)
        if coverage.get("complete") is not True:
            counts = coverage.get("missing_counts") or {}
            detail = ", ".join(f"{key}={int(value)}" for key, value in sorted(counts.items()))
            raise ReadModelUnavailable("project financial inputs require complete source coverage: " + detail)
        identities = provider.publication_flow_identities(project_ids=projects)
        metadata = _financial_publication_metadata(fetchall, org_id="local", project_ids=projects)
        return coverage, {project: {
            "flow_identity": identities[project],
            "metadata": metadata[project],
            "candidate_inputs_hash": candidate_inputs_hash,
        } for project in projects}

    coverage, publication = (await _build_with_transaction_reader(cur, read_publication_inputs)
                             if projects else ({}, {}))

    def prepared_size(_fetchall):
        # One coverage record describes the entire scope. Each final proof
        # includes and accounts for its own complete copy at publication.
        return _serialized_preparation_bytes({"values": prepared.values_by_project, "source_coverage": coverage,
                                              "publication": publication,
                                              "snapshot": snapshot.retained_inputs()})

    retained_bytes = await _build_with_transaction_reader(cur, prepared_size)
    if retained_bytes > MAX_PREPARED_BYTES:
        raise ReadModelUnavailable("financial preparation exceeds the bounded publication capacity")
    return PreparedFinancialPublication(snapshot, prepared, publication, coverage, candidate_inputs_hash, retained_bytes)


async def _publish_project_financial_inputs(cur, job, guard, plan):
    """Write comparisons, seals and financial output after the fresh input check."""
    from .analysis_projections import _ANALYSIS_INPUT_ROW_LIMIT
    from .dependency_scopes import validate_projection_scope
    from .ledger_comparison_refresh import refresh_ledger_comparisons
    from .ledger_projection import comparison_content_hash
    from .project_facts_publication import MAX_PREPARED_BYTES
    from .project_publication_inputs import capture_project_input_proofs
    from .project_rollup_jobs import publish_prepared_project_rollup
    from .project_runtime_outputs import (
        load_publication_terminal_jobs,
        persist_terminal_coverage,
        publication_terminal_coverage,
    )

    prepared = plan.financial
    if prepared.replay is not None:
        return prepared.replay
    ledger_projects = await refresh_ledger_comparisons(cur, job)
    projects = tuple(sorted(prepared.values_by_project))
    comparison_projects = (projects if guard.scope.comparison_project_ids is None
                           else guard.scope.comparison_project_ids)
    if not set(ledger_projects) <= set(comparison_projects):
        raise ReadModelUnavailable("financial preparation omits affected ledger inputs")
    terminal_jobs = await load_publication_terminal_jobs(cur, deferred=True)
    await cur.execute("select project_id,row_kind,row_id,status,ledger_amount,flow_amount,"
                      "line_refs,project_names,reason from business_financial_ledger_comparisons "
                      "where org_id=%s and project_id=any(%s::text[]) and is_deleted=0 "
                      "order by project_id,row_kind,row_id limit %s",
                      ("local", list(projects), _ANALYSIS_INPUT_ROW_LIMIT + 1))
    rows = await cur.fetchall()
    if len(rows) > _ANALYSIS_INPUT_ROW_LIMIT:
        raise ReadModelUnavailable("ledger comparison inputs exceed the bounded publication capacity")
    comparisons = {project: [] for project in projects}
    for row in rows:
        comparisons[row["project_id"]].append({**row, **{
            key: str(row[key]) if row[key] is not None else None for key in ("ledger_amount", "flow_amount")}})
    del rows
    from .vendor_repair_publication import verified_skipped_financial_jobs

    shared_skips = await verified_skipped_financial_jobs(cur) if projects else set()
    coverage_refs = {}
    by_project = {}
    for project in projects:
        ids = tuple(sorted(shared_skips.union(publication_terminal_coverage(terminal_jobs, project))))
        by_project[project] = ids
        if ids not in coverage_refs:
            coverage_refs[ids] = await persist_terminal_coverage(cur, org_id="local", job_ids=ids)
    publication = {project: {**plan.publication[project],
        "source_coverage": plan.source_coverage,
        "ledger_comparison_hash": comparison_content_hash(comparisons[project]),
        "ledger_comparison_input_hash": job.get("_ledger_comparison_input_hashes", {}).get(project, ""),
        "terminal_coverage_hash": coverage_refs[by_project[project]],
    } for project in projects}
    proofs = await capture_project_input_proofs(cur, org_id="local", project_ids=projects, guard=guard,
                                               snapshot=plan.snapshot, include_hash=False, financial_only=True)
    if set(proofs) != set(projects):
        raise ReadModelUnavailable("financial publication has incomplete project input proofs")
    retained_bytes = plan.retained_bytes + _serialized_preparation_bytes(comparisons)
    if retained_bytes > MAX_PREPARED_BYTES:
        raise ReadModelUnavailable("financial input proofs exceed the bounded publication capacity")
    coverage_bytes = _serialized_preparation_bytes(plan.source_coverage)
    largest_proof = 0
    for project in projects:
        proof = {**proofs[project]["proof"], "schema_version": 2, "publication": publication[project]}
        encoded = json.dumps(proof, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
        # The decoded proofs point to the same coverage object as the plan.
        # Only the writer's current page retains independent complete encodings.
        largest_proof = max(largest_proof, len(encoded))
        retained_bytes += len(encoded) - coverage_bytes + 64
        if retained_bytes + largest_proof > MAX_PREPARED_BYTES:
            raise ReadModelUnavailable("financial input proofs exceed the bounded publication capacity")
        proofs[project] = {"proof": proof, "hash": hashlib.sha256(encoded).hexdigest(), "encoded_bytes": len(encoded)}
        del encoded
    # The publisher validates the full vector before its first database work
    # and independently checks each final proof/hash. Keep the post-write check.
    result = await publish_prepared_project_rollup(cur, job, prepared, input_proofs_by_project=proofs,
        seal_page_bytes=MAX_PREPARED_BYTES - retained_bytes,
        previous_values_by_project={project: entry["values"] for project, entry in plan.snapshot.financial_baseline.items()})
    await validate_projection_scope(cur, guard)
    return result


def _financial_publication_metadata(fetchall, *, org_id, project_ids):
    """Read shared revision metadata once, then its project bindings as a batch."""
    from .analysis_projections import _metadata

    # Project bindings are supplied by the grouped query below. Do not also
    # aggregate their union only to overwrite all five scoped components.
    common = _metadata(fetchall, org_id=org_id, view_key="cost_code", project_ids=(),
                       prepared_project_revision=1)
    rows = fetchall(f"""with requested as materialized (select unnest(%s::text[]) as project_id),
      contract_bindings as (
        select matched.project_id,contract.id,coalesce(contract.revision,0)
          + coalesce(sum(coalesce(line.revision,0)),0) as revision_binding
        from cloud_contract_ledger contract
        left join cloud_contract_ledger_lines line on line.org_id=contract.org_id
          and line.contract_id=contract.id and coalesce(line.is_deleted,0)=0
        cross join lateral (select distinct unnest(array[contract.project_id,
          coalesce(line.project_id,contract.project_id)]) as project_id) matched
        where contract.org_id=%s and coalesce(contract.is_deleted,0)=0
          and matched.project_id in (select project_id from requested)
        group by matched.project_id,contract.id,contract.revision
      ), contracts as (select project_id,sum(revision_binding) as revision from contract_bindings group by project_id),
      ledgers as (select project_id,sum(revision) as revision from business_financial_ledgers
        where org_id=%s and project_id=any(%s::text[]) group by project_id),
      costs as (select project_id,sum(revision) as revision from cloud_off_process_cost
        where org_id=%s and project_id=any(%s::text[]) group by project_id)
      select requested.project_id,case when project.project_id is null then 0 else 1 end as project_count,
        coalesce(project.revision,0) as project_revision_sum,coalesce(contracts.revision,0) as contract_revision_sum,
        coalesce(ledgers.revision,0) as financial_ledger,coalesce(costs.revision,0) as off_process
      from requested left join {project_directory_sql()} project on project.org_id=%s
        and project.project_id=requested.project_id and coalesce(project.is_deleted,0)=0
      left join contracts on contracts.project_id=requested.project_id
      left join ledgers on ledgers.project_id=requested.project_id
      left join costs on costs.project_id=requested.project_id order by requested.project_id""",
      (list(project_ids), org_id, org_id, list(project_ids), org_id, list(project_ids), org_id))
    if {row["project_id"] for row in rows} != set(project_ids):
        raise ReadModelUnavailable("financial publication metadata omits an input project")
    return {row["project_id"]: {**common, "component_revisions": {**common["component_revisions"],
        **{key: int(value) for key, value in row.items() if key != "project_id"}}} for row in rows}


async def _prepare_project_materialization(cur, job, snapshot):
    """Read, assemble, hash and encode one target before taking its input locks."""
    from .deferred_project_publication import (
        DEFERRED_PUBLICATION_MODE,
        project_facts_target_key,
        read_project_input_status,
    )
    from .job_control import checkpoint_job
    from .project_facts_publication import (
        MAX_PREPARED_BYTES,
        bind_project_facts,
        prepare_project_facts,
        prepare_publication_candidates,
    )

    request = job.get("request_scope") or {}
    project = str(request.get("project_id") or "").strip()
    org_id = str(request.get("org_id") or "local")
    target = request.get("target_key")
    input_hash = request.get("input_hash")
    if (request.get("publication_mode") != DEFERRED_PUBLICATION_MODE or not project
            or not isinstance(target, str) or len(target) != 64
            or not isinstance(input_hash, str) or len(input_hash) != 64):
        raise ReadModelUnavailable("project materialization request has no validated target")
    snapshot_bytes = await _build_with_transaction_reader(cur, lambda _fetchall:
        _serialized_preparation_bytes({"snapshot": snapshot.retained_inputs(), "org_id": org_id,
                                      "project_id": project, "target_key": target, "input_hash": input_hash}))
    if snapshot_bytes > MAX_PREPARED_BYTES:
        raise ReadModelUnavailable("project preparation exceeds the bounded publication capacity")
    state = await _build_with_transaction_reader(cur, lambda fetchall:
        read_project_input_status(fetchall, org_id=org_id, project_id=project))
    revision = int(state.get("financial_revision") or request.get("financial_revision") or 0)
    values = state.get("financial_values") or {}
    current_target = (project_facts_target_key(org_id=org_id, project_id=project,
        input_hash=state["input_hash"], financial_output_revision=int(values.get("financial_output_revision") or 0),
        display_revision=state.get("display_revision", 0))
        if state.get("state") == "ready" else None)
    if current_target != target or state.get("input_hash") != input_hash:
        return PreparedProjectMaterialization(snapshot, org_id, project, revision, target, input_hash,
                                               superseded=True, retained_bytes=snapshot_bytes)
    await checkpoint_job(job, stage="project_facts", current=1, total=3)
    existing = await _complete_project_fact_head(cur, org_id=org_id, project_id=project,
                                                target_key=target, input_hash=input_hash)
    if existing is not None:
        return PreparedProjectMaterialization(snapshot, org_id, project, existing["revision"], target, input_hash,
                                               existing=existing, retained_bytes=snapshot_bytes)
    publication = state["input_proof"].get("publication")
    covered_terminal_jobs = state.get("included_terminal_jobs")
    if (not isinstance(publication, dict)
            or not isinstance(covered_terminal_jobs, list)
            or len(covered_terminal_jobs) > 10000
            or any(not isinstance(item, str) or not item for item in covered_terminal_jobs)
            or not isinstance(publication.get("metadata"), dict)
            or not isinstance(publication.get("flow_identity"), dict)
            or not isinstance(publication.get("source_coverage"), dict)
            or publication["source_coverage"].get("complete") is not True
            or not isinstance(publication.get("ledger_comparison_hash"), str)
            or len(publication["ledger_comparison_hash"]) != 64
            or not isinstance(publication.get("candidate_inputs_hash"), str)
            or len(publication["candidate_inputs_hash"]) != 64):
        raise ReadModelUnavailable("project financial inputs have no sealed publication coverage")
    candidates = await prepare_publication_candidates(cur, org_id=org_id, project_ids=(project,), master_only=True)
    if state.get("display_revision", 0) > int(publication["metadata"]["component_revisions"].get("flow") or 0):
        from .postgres_read_models import PostgresReadModelProvider

        # Financial seals deliberately survive notes. Refresh only presentation
        # metadata/identity under the captured input snapshot, not their money.
        def current_display(fetchall):
            provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall,
                                                 query_runner_trust_jsonb=True)
            return (_financial_publication_metadata(fetchall, org_id=org_id, project_ids=(project,))[project],
                    provider.publication_flow_identities(project_ids=(project,))[project])

        metadata, flow_identity = await _build_with_transaction_reader(cur, current_display)
        publication = {**publication, "metadata": metadata, "flow_identity": flow_identity}
    prepared = await prepare_project_facts(cur, org_id=org_id, project_id=project, financial_values=values,
        source_coverage=publication.get("source_coverage"), flow_identity=publication.get("flow_identity"),
        prepared_metadata=publication.get("metadata"), financial_changed=False, candidate_inputs=candidates)
    if prepared["facts"]["scope"]["ledger_comparison_hash"] != publication.get("ledger_comparison_hash"):
        raise ReadModelUnavailable("project ledger comparison differs from its sealed financial inputs")
    prepared["included_terminal_jobs"] = covered_terminal_jobs
    await checkpoint_job(job, stage="project_facts", current=2, total=3)
    sized_bound = await _build_with_transaction_reader(cur, lambda _fetchall:
        bind_project_facts(prepared, revision=revision, directory=candidates.get("directory"),
                           shared_subtrees=candidates.get("shared_subtrees"), include_size=True))
    bound, raw_bytes = sized_bound[:-1], sized_bound[-1]
    # Match the existing prepared-packet capacity and retain only the one
    # already-bound packet after this function returns. Encoder JSON/gzip and
    # shared-fragment limits continue to apply independently.
    retained_bytes = snapshot_bytes + raw_bytes + len(bound[3]) + _serialized_preparation_bytes({
        "publication": publication, "manifest": bound[2], "covered_jobs": bound[4]})
    if retained_bytes > MAX_PREPARED_BYTES:
        raise ReadModelUnavailable("project preparation exceeds the bounded publication capacity")
    return PreparedProjectMaterialization(snapshot, org_id, project, revision, target, input_hash,
                                           publication=publication, bound=bound, retained_bytes=retained_bytes,
                                           display_revision=state.get("display_revision", 0))


async def materialize_project_facts(cur, job):
    """Atomically publish an already-encoded target after its fresh input check."""
    from .deferred_project_publication import read_project_input_status, target_for_status
    from .dependency_scopes import validate_projection_scope
    from .project_publication_inputs import ProjectPublicationInputsChanged

    plan = job.get("_deferred_prepared")
    if not isinstance(plan, PreparedProjectMaterialization):
        raise ReadModelUnavailable("project materialization requires a prepared input snapshot")
    state = await _build_with_transaction_reader(cur, lambda fetchall:
        read_project_input_status(fetchall, org_id=plan.org_id, project_id=plan.project_id))
    current_target = (target_for_status(org_id=plan.org_id, project_id=plan.project_id, status=state)
                      if state["state"] == "ready" else None)
    if current_target != plan.target_key:
        return MaterializedProjectFactsResult(plan.revision, 0, plan.target_key, plan.input_hash, superseded=True)
    if plan.superseded:
        raise ProjectPublicationInputsChanged("requested project target became available after preparation")
    existing = await _complete_project_fact_head(cur, org_id=plan.org_id, project_id=plan.project_id,
                                                target_key=plan.target_key, input_hash=plan.input_hash)
    if existing is not None:
        return MaterializedProjectFactsResult(existing["revision"], existing["row_count"], plan.target_key, plan.input_hash)
    if plan.bound is None or plan.publication is None:
        raise ReadModelUnavailable("prepared project transfer is no longer available")
    guard = job["_dependency_guard"]
    await validate_projection_scope(cur, guard)
    # R remains the verified F observed by preparation. An unrelated F may
    # advance while K stays the same; re-encoding under this lock is unnecessary.
    manifest = await publish_project_analysis(cur, org_id=plan.org_id, project_id=plan.project_id, revision=plan.revision,
        candidate_inputs_hash=plan.publication.get("candidate_inputs_hash", ""), bound=plan.bound,
        ledger_comparison_input_hash=plan.publication.get("ledger_comparison_input_hash", ""),
        terminal_jobs=[], input_hash=plan.input_hash, target_key=plan.target_key, display_revision=plan.display_revision)
    if manifest.get("target_key") != plan.target_key or manifest.get("input_hash") != plan.input_hash:
        raise ReadModelUnavailable("project materialization did not publish its requested input identity")
    await validate_projection_scope(cur, guard)
    return MaterializedProjectFactsResult(plan.revision, manifest["facts"]["row_count"], plan.target_key, plan.input_hash)


async def _complete_project_fact_head(cur, *, org_id, project_id, target_key, input_hash):
    """Reuse an immutable head only after its complete stored facts validate."""
    import gzip
    import io

    from costflow.services.project_facts import decode_project_facts
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

    from .deferred_project_publication import project_facts_target_key
    from .runtime_snapshot_transfer import MAX_ENCODED_BYTES, MAX_JSON_BYTES

    await cur.execute("select head.revision,head.schema_version,head.manifest,snapshot.content_hash,"
                      "snapshot.payload_gzip,snapshot.contract_version from business_project_analysis_heads head "
                      "left join business_project_runtime_snapshots snapshot on snapshot.org_id=head.org_id "
                      "and snapshot.project_id=head.project_id and snapshot.revision=head.revision and snapshot.content_hash=head.manifest#>>'{facts,content_hash}' "
                      "and snapshot.view_key='project_facts' where head.org_id=%s and head.project_id=%s",
                      (org_id, project_id))
    row = await cur.fetchone()
    if row is None or (row.get("manifest") or {}).get("target_key") != target_key:
        return None
    manifest = _validated_manifest(row["manifest"])
    if (row["schema_version"] != SCHEMA_VERSION or manifest.get("input_hash") != input_hash
            or row["contract_version"] != PRESENTATION_CONTRACT_VERSION
            or row["content_hash"] != manifest["facts"]["content_hash"]):
        raise ReadModelUnavailable("requested project head is incomplete")

    def verify(_fetchall):
        encoded = bytes(row["payload_gzip"] or b"")
        if not encoded or len(encoded) > MAX_ENCODED_BYTES:
            raise ReadModelUnavailable("requested project transfer exceeds its bounded capacity")
        with gzip.GzipFile(fileobj=io.BytesIO(encoded)) as stream:
            raw = stream.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            raise ReadModelUnavailable("requested project JSON exceeds its bounded capacity")
        facts, _scope, _canonical = decode_project_facts(raw, expected_hash=row["content_hash"],
            expected_org_id=org_id, expected_project_id=project_id)
        if str(row["revision"]) != facts["revision"] or len(facts["leaves"]) != manifest["facts"]["row_count"]:
            raise ReadModelUnavailable("requested project head does not describe its complete facts")
        financial_rows = facts["scope"]["project_financial_rows"]
        if (len(financial_rows) != 1 or financial_rows[0]["project_id"] != project_id
                or project_facts_target_key(org_id=org_id, project_id=project_id, input_hash=input_hash,
                    financial_output_revision=financial_rows[0]["values"].get("financial_output_revision"),
                    display_revision=manifest.get("display_revision", 0)) != target_key):
            raise ReadModelUnavailable("requested project head has a different financial identity")
        return {"revision": int(row["revision"]), "row_count": len(facts["leaves"])}

    return await _build_with_transaction_reader(cur, verify)


async def publish_project_analysis(cur, *, org_id: str, project_id: str, revision: int, candidate_inputs_hash="",
                                   source_coverage=None, prepared=None, ledger_comparison_input_hash=None, terminal_jobs=None,
                                   candidate_inputs=None, input_hash=None, target_key=None, bound=None,
                                   display_revision=0) -> dict:
    """Store one compact project generation and switch its head atomically."""
    from psycopg.types.json import Jsonb

    from .postgres_read_models import PostgresReadModelProvider
    from .project_facts_publication import bind_project_facts, prepare_project_facts
    from .project_runtime_outputs import persist_project_facts

    await cur.execute("select revision,manifest from business_project_analysis_heads where org_id=%s and project_id=%s for update",
                      (org_id, project_id))
    previous = await cur.fetchone()
    previous_revision = int(previous["revision"]) if previous else revision
    if type(display_revision) is not int or display_revision < 0:
        raise ReadModelUnavailable("analysis display revision is malformed")
    if previous and previous_revision >= revision:
        if previous_revision > revision:
            raise ReadModelUnavailable("analysis publication revision did not advance")
        prior_display = previous["manifest"].get("display_revision", 0)
        if display_revision == prior_display:
            if target_key is not None and previous["manifest"].get("target_key") != target_key:
                raise ReadModelUnavailable("analysis publication target changed without a new display identity")
            return _validated_manifest(previous["manifest"])
        if display_revision < prior_display:
            raise ReadModelUnavailable("analysis display revision did not advance")
    if prepared is None and bound is None:
        if source_coverage is None:
            source_coverage = await _build_with_transaction_reader(cur, lambda fetchall:
                PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall,
                                          query_runner_trust_jsonb=True).source_projection_coverage())
        await cur.execute("select values from business_project_financial_current_read where org_id=%s and project_id=%s",
                          (org_id, project_id))
        financial = await cur.fetchone()
        if financial is None:
            raise ReadModelUnavailable("project financial facts are unavailable")
        prepared = await prepare_project_facts(cur, org_id=org_id, project_id=project_id,
                                               financial_values=financial["values"], source_coverage=source_coverage)
    if bound is None:
        bound = await _build_with_transaction_reader(
            cur, lambda _fetchall: bind_project_facts(prepared, revision=revision,
                directory=(candidate_inputs or {}).get("directory"), shared_subtrees=(candidate_inputs or {}).get("shared_subtrees")))
    facts, digest, metadata, encoded, covered_jobs = bound
    manifest = {"component_revisions": facts["component_revisions"], "views": sorted(PROJECT_ANALYSIS_VIEWS),
                "facts": {"content_hash": digest, "row_count": len(facts["leaves"])},
                "ledger_comparison_hash": facts["scope"]["ledger_comparison_hash"],
                "ledger_comparison_input_hash": (ledger_comparison_input_hash if ledger_comparison_input_hash is not None
                                                 else (previous or {}).get("manifest", {}).get("ledger_comparison_input_hash", "")),
                "candidate_inputs_hash": candidate_inputs_hash}
    if input_hash is not None or target_key is not None:
        if not isinstance(input_hash, str) or len(input_hash) != 64 or not isinstance(target_key, str) or len(target_key) != 64:
            raise ReadModelUnavailable("project fact publication has an invalid input identity")
        manifest.update(input_hash=input_hash, target_key=target_key)
    if display_revision:
        manifest["display_revision"] = display_revision
    manifest["content_hash"] = canonical_content_hash(manifest)
    await cur.execute("insert into business_project_analysis_heads(org_id,project_id,revision,schema_version,manifest) "
                      "values(%s,%s,%s,%s,%s) on conflict(org_id,project_id) do update set revision=excluded.revision,"
                      "schema_version=excluded.schema_version,manifest=excluded.manifest,generated_at=now()",
                      (org_id, project_id, revision, SCHEMA_VERSION, Jsonb(manifest)))
    await persist_project_facts(cur, org_id=org_id, project_id=project_id, revision=revision,
                                previous_revision=previous_revision, facts=facts, digest=digest,
                                metadata=metadata, encoded=encoded,
                                included_terminal_jobs=covered_jobs, terminal_jobs=terminal_jobs,
                                previous_content_hash=(previous or {}).get("manifest", {}).get("facts", {}).get("content_hash"))
    await cur.execute("delete from business_project_analysis_rows where org_id=%s and project_id=%s and revision<>%s",
                      (org_id, project_id, previous_revision))
    return manifest


async def republish_project_candidates(cur, *, org_id, project_id, revision, candidate_inputs_hash, source_coverage=None):
    from .project_facts_publication import prepare_project_candidates

    prepared = await prepare_project_candidates(cur, org_id=org_id, project_id=project_id)
    return await publish_project_analysis(cur, org_id=org_id, project_id=project_id, revision=revision,
                                         candidate_inputs_hash=candidate_inputs_hash, source_coverage=source_coverage,
                                         prepared=prepared)


def read_project_analysis_page(fetchall, *, org_id, project_id, view_key, limit=100, cursor="", granularity="month",
                               include_payment_widget=True, input_target=None):
    """Legacy paged API over the same facts; no second set of persisted rows."""
    from costflow.services.project_fact_views import build_project_view_native

    from .analysis_projections import (
        _build_payment_rows,
        _decode_cursor,
        _encode_cursor,
        _scope_hash,
    )
    from .project_runtime_outputs import read_project_runtime

    if view_key not in PROJECT_ANALYSIS_VIEWS or granularity not in PAYMENT_VARIANTS:
        raise ValueError("unsupported project analysis view or granularity")
    facts, digest, revision, generated_at = read_project_runtime(
        fetchall, org_id=org_id, project_id=project_id, view_key="project_facts", metadata_only=False,
        input_target=input_target)
    native = build_project_view_native(facts, view_key, expected_hash=digest,
                                      expected_org_id=org_id, expected_project_id=project_id)
    rows = native["rows"]
    if view_key == "payment":
        entries = {row["code"]: row for row in facts["scope"]["cost_code_rows"]}
        summary = facts["scope"]["project_financial_rows"][0]["values"]
        payments = [{"project_id": pid, "cost_code": code, "pay_date": date, "amount": amount,
                     "cost_code_description": entries.get(code, {}).get("description", ""),
                     "cost_code_description_zh": entries.get(code, {}).get("desc_zh", ""),
                     "project_name": summary.get("summary_project_name", ""),
                     "budget_amount": summary.get("summary_budget_amount", 0),
                     "dynamic_cost": summary.get("summary_dynamic_cost", 0),
                     "incurred_cost": summary.get("summary_incurred_cost", 0)}
                    for pid, code, date, amount in facts["payment_facts"]["events"]]
        rows = _build_payment_rows([], payments, granularity=granularity, sourced_periods_only=True)
    rows = [{key: value for key, value in row.items() if key != "_sort_key"} for row in rows]
    variant = granularity if view_key == "payment" else ""
    bound_revision = f"{SCHEMA_VERSION}:{revision}:{digest}"
    scope_hash = _scope_hash((project_id,), variant, ())
    key = _decode_cursor(cursor, view_key=view_key, projection_revision=bound_revision, scope_hash=scope_hash)
    if key and (not key.isdigit() or len(key) > 12 or int(key) >= len(rows)):
        raise InvalidReadModelCursor("invalid project analysis page ordinal")
    after = int(key) if key else -1
    count = max(1, min(int(limit), 1000))
    page = rows[after + 1:after + count + 1]
    has_more = after + count + 1 < len(rows)
    payload = {"schema_version": "analysis_projection.v2", "view_key": view_key,
               "projection_revision": bound_revision, "component_revisions": facts["component_revisions"],
               "generated_at": generated_at, "project_ids": [project_id], "rows": page,
               "limit": count, "granularity": variant, "record_keys": [], "has_more": has_more,
               "next_cursor": _encode_cursor(view_key=view_key, projection_revision=bound_revision, scope_hash=scope_hash,
                                             key=str(after + len(page))) if has_more else "",
               "source_complete": True, "empty_authority_verified": not page and not cursor,
               "total_count": len(rows), "published_content_hash": canonical_content_hash(rows)}
    if view_key == "cost_code":
        payload["contract_links"] = {**facts["contract_links"], "projection_revision": bound_revision}
    if view_key == "payment" and include_payment_widget:
        payload["widget_payload"] = native["widget_payload"]
    payload["canonical_hash"] = canonical_content_hash(payload)
    return payload
