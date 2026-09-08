"""Publish project analysis once, then read bounded pages of that generation."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from threading import Event

from costflow.services.project_fact_views import (
    build_subject_supplier_rows as build_subject_supplier_rows,
)

from .change_events import canonical_content_hash
from .read_models import InvalidReadModelCursor, ReadModelUnavailable

# v9 publishes one canonical fact bundle; desktop views are built locally.
SCHEMA_VERSION = "project_analysis.v9"
PROJECT_ANALYSIS_VIEWS = frozenset({"cost_code", "fee_category", "supplier", "payment", "cost_summary_detail"})
PAYMENT_VARIANTS = ("month", "week", "half_month", "quarter")


def _validated_manifest(value):
    if isinstance(value, dict) and "facts" in value:
        facts = value["facts"]
        if (value.get("views") != sorted(PROJECT_ANALYSIS_VIEWS)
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


async def _build_with_transaction_reader(cur, build: Callable):
    """Reuse the domain's synchronous readers on this job's transaction.

    Queries run on the owning event loop, in order; pure presentation building
    runs off that loop. Cancellation drains the builder before its connection
    can roll back or be returned to the pool.
    """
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
        contract.preview_url,contract.download_url,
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
    identity = {"schema_version": "contract_links.v1", "project_ids": list(projects), "items": items}
    return {**identity, "revision": canonical_content_hash(identity)[:24]}


async def rebuild_project_analysis(cur, job):
    """Prepare protected project facts, then atomically publish their small heads."""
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
                          "join cloud_project_master project on project.org_id=head.org_id and project.project_id=head.project_id "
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
    prepared_bytes = sum(len(part) for _value, parts in shared.values() for part in parts)
    retained_shared = {id(shared)}

    async def retain(project_id, packet):
        nonlocal prepared_bytes
        compressed = await _build_with_transaction_reader(cur, lambda _fetchall: compact_prepared_facts(
            packet, directory=(candidate_inputs or {}).get("directory"), shared_subtrees=shared))
        prepared_bytes += len(compressed)
        if isinstance(compressed, PreparedCandidateFacts) and id(compressed.shared_subtrees) not in retained_shared:
            retained_shared.add(id(compressed.shared_subtrees))
            prepared_bytes += sum(len(part) for _value, parts in compressed.shared_subtrees.values() for part in parts)
        if prepared_bytes > MAX_PREPARED_BYTES:
            raise ReadModelUnavailable("project publication exceeds the bounded prepared-data capacity")
        prepared[project_id] = compressed

    def provider_for(fetchall):
        return PostgresReadModelProvider("", org_id="local", query_runner=fetchall, query_runner_trust_jsonb=True)
    coverage = await _build_with_transaction_reader(cur, lambda fetchall:
        provider_for(fetchall).project_input_coverage(project_ids=tuple(active))) if active else None
    flow_identities = await _build_with_transaction_reader(cur, lambda fetchall:
        provider_for(fetchall).publication_flow_identities(project_ids=tuple(active))) if len(active) > 1 else None
    for project_id in active:
        financial_values = prepared_rollup.values_by_project.get(project_id)
        if financial_values is None:
            await cur.execute("select values from business_project_rollup_rows where org_id='local' and project_id=%s",
                              (project_id,))
            previous = await cur.fetchone()
            if previous is None:
                raise ReadModelUnavailable("ledger annotations have no published project financial facts")
            financial_values = previous["values"]
        await retain(project_id, await prepare_project_facts(cur, org_id="local", project_id=project_id,
                                                             financial_values=financial_values, source_coverage=coverage,
                                                             financial_changed=prepared_rollup.financial_changed,
                                                             candidate_inputs=candidate_inputs,
                                                             flow_identity=flow_identities[project_id] if flow_identities is not None else None))
    # Only a real shared-directory writer may advance other projects' dropdowns.
    # Copy their verified facts; never repeat their financial calculations.
    for project_id in candidate_projects:
        await retain(project_id, await prepare_project_candidates(cur, org_id="local", project_id=project_id,
                                                                  candidate_inputs=candidate_inputs))
    await validate_projection_scope(cur, guard)
    result = await publish_prepared_project_rollup(cur, job, prepared_rollup)
    terminal_jobs = await load_publication_terminal_jobs(cur)
    for project_id, packet in prepared.items():
        await publish_project_analysis(cur, org_id="local", project_id=project_id, revision=result.output_revision,
                                       candidate_inputs_hash=candidate_inputs_hash, prepared=packet,
                                       ledger_comparison_input_hash=job.get("_ledger_comparison_input_hashes", {}).get(project_id),
                                       terminal_jobs=terminal_jobs, candidate_inputs=candidate_inputs)
    if guard.scope.global_write:
        await cur.execute("delete from business_project_analysis_heads head where org_id='local' and not exists("
                          "select 1 from cloud_project_master project where project.org_id=head.org_id "
                          "and project.project_id=head.project_id and coalesce(project.is_deleted,0)=0)")
        await cur.execute("delete from business_project_analysis_rows rows where org_id='local' and not exists("
                          "select 1 from business_project_analysis_heads head where head.org_id=rows.org_id and head.project_id=rows.project_id)")
    await validate_projection_scope(cur, guard)
    return result


async def publish_project_analysis(cur, *, org_id: str, project_id: str, revision: int, candidate_inputs_hash="",
                                   source_coverage=None, prepared=None, ledger_comparison_input_hash=None, terminal_jobs=None,
                                   candidate_inputs=None) -> dict:
    """Store one compact project generation and switch its head atomically."""
    from psycopg.types.json import Jsonb

    from .postgres_read_models import PostgresReadModelProvider
    from .project_facts_publication import bind_project_facts, prepare_project_facts
    from .project_runtime_outputs import persist_project_facts

    await cur.execute("select revision,manifest from business_project_analysis_heads where org_id=%s and project_id=%s for update",
                      (org_id, project_id))
    previous = await cur.fetchone()
    previous_revision = int(previous["revision"]) if previous else revision
    if previous and previous_revision >= revision:
        if previous_revision == revision:
            await cur.execute("select manifest from business_project_analysis_heads where org_id=%s and project_id=%s",
                              (org_id, project_id))
            return _validated_manifest((await cur.fetchone())["manifest"])
        raise ReadModelUnavailable("analysis publication revision did not advance")
    if prepared is None:
        if source_coverage is None:
            source_coverage = await _build_with_transaction_reader(cur, lambda fetchall:
                PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall,
                                          query_runner_trust_jsonb=True).source_projection_coverage())
        await cur.execute("select values from business_project_rollup_rows where org_id=%s and project_id=%s",
                          (org_id, project_id))
        financial = await cur.fetchone()
        if financial is None:
            raise ReadModelUnavailable("project financial facts are unavailable")
        prepared = await prepare_project_facts(cur, org_id=org_id, project_id=project_id,
                                               financial_values=financial["values"], source_coverage=source_coverage)
    facts, digest, metadata, encoded, covered_jobs = await _build_with_transaction_reader(
        cur, lambda _fetchall: bind_project_facts(prepared, revision=revision,
            directory=(candidate_inputs or {}).get("directory"), shared_subtrees=(candidate_inputs or {}).get("shared_subtrees")))
    manifest = {"component_revisions": facts["component_revisions"], "views": sorted(PROJECT_ANALYSIS_VIEWS),
                "facts": {"content_hash": digest, "row_count": len(facts["leaves"])},
                "ledger_comparison_hash": facts["scope"]["ledger_comparison_hash"],
                "ledger_comparison_input_hash": (ledger_comparison_input_hash if ledger_comparison_input_hash is not None
                                                 else (previous or {}).get("manifest", {}).get("ledger_comparison_input_hash", "")),
                "candidate_inputs_hash": candidate_inputs_hash}
    manifest["content_hash"] = canonical_content_hash(manifest)
    await cur.execute("insert into business_project_analysis_heads(org_id,project_id,revision,schema_version,manifest) "
                      "values(%s,%s,%s,%s,%s) on conflict(org_id,project_id) do update set revision=excluded.revision,"
                      "schema_version=excluded.schema_version,manifest=excluded.manifest,generated_at=now()",
                      (org_id, project_id, revision, SCHEMA_VERSION, Jsonb(manifest)))
    await persist_project_facts(cur, org_id=org_id, project_id=project_id, revision=revision,
                                previous_revision=previous_revision, facts=facts, digest=digest,
                                metadata=metadata, encoded=encoded,
                                included_terminal_jobs=covered_jobs, terminal_jobs=terminal_jobs)
    await cur.execute("delete from business_project_analysis_rows where org_id=%s and project_id=%s and revision<>%s",
                      (org_id, project_id, previous_revision))
    return manifest


async def republish_project_candidates(cur, *, org_id, project_id, revision, candidate_inputs_hash, source_coverage=None):
    from .project_facts_publication import prepare_project_candidates

    prepared = await prepare_project_candidates(cur, org_id=org_id, project_id=project_id)
    return await publish_project_analysis(cur, org_id=org_id, project_id=project_id, revision=revision,
                                         candidate_inputs_hash=candidate_inputs_hash, source_coverage=source_coverage,
                                         prepared=prepared)


def read_project_analysis_page(fetchall, *, org_id, project_id, view_key, limit=100, cursor="", granularity="month", include_payment_widget=True):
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
        fetchall, org_id=org_id, project_id=project_id, view_key="project_facts", metadata_only=False)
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
