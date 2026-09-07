"""Publish project analysis once, then read bounded pages of that generation."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable, Mapping
from decimal import Decimal
from threading import Event

from .change_events import canonical_content_hash
from .read_models import InvalidReadModelCursor, ReadModelUnavailable

# v8 restores budget/contract presentation and stores sourced payment periods.
SCHEMA_VERSION = "project_analysis.v8"
PROJECT_ANALYSIS_VIEWS = frozenset({"cost_code", "fee_category", "supplier", "payment", "cost_summary_detail"})
PAYMENT_VARIANTS = ("month", "week", "half_month", "quarter")


def _validated_manifest(value):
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


def build_subject_supplier_rows(scope: Mapping, masters: list[dict]) -> list[dict]:
    """Group the exact subject details, including manual and ledger costs."""
    from .analysis_projections import _supplier_row

    by_id = {str(row["vendor_id"]): row for row in masters}
    groups = {}
    identities = defaultdict(set)
    for flow in scope.get("flows", ()):
        if str(flow.get("include_in_dynamic") or "").strip().lower() in {"no", "false", "0", "否"}:
            continue
        vendor_id = str(flow.get("vendor_id") or "")
        master = by_id.get(vendor_id)
        name = str((master or {}).get("vendor_name") or flow.get("vendor_name") or flow.get("payee") or "").strip()
        group_key = f"master:{vendor_id}" if master else f"unmatched:{name}" if name else "empty:"
        if group_key not in groups:
            groups[group_key] = {
                "group_key": group_key, "section": "confirmed" if master else "unconfirmed",
                "vendor_id": vendor_id if master else "", "vendor_name": name,
                "vendor_number": str((master or {}).get("vendor_number") or ""),
                "vendor_scope_of_work": str((master or {}).get("scope_of_work") or ""),
                "vendor_scope_cost_codes": str((master or {}).get("scope_cost_codes") or ""),
                "retirement_notes": (master or {}).get("retirement_notes") or [],
                "sort_key": ("2:" if not master else "1:" if master.get("is_supplemental") else "0:") + name.casefold() + ":" + group_key,
                "split_amount": Decimal(0), "flow_count": 0,
            }
        identity = (str(flow.get("source_key") or ""), str(flow.get("record_key") or flow.get("row_id") or ""))
        if not flow.get("is_off_process"):
            identities[group_key].add(identity)
        groups[group_key]["split_amount"] += Decimal(str(flow.get("split_amount") or 0))
    for key, group in groups.items():
        group["flow_count"] = len(identities[key])
    return sorted((_supplier_row(group) for group in groups.values()), key=lambda row: row["_sort_key"])


async def _input_generation(cur) -> list[dict]:
    """Fence committed inputs without holding source locks during presentation.

    Input/OCC revisions are monotonic and retained for tombstones. Publication
    counters cover replaced derived rows. Progress/heartbeat writes are excluded
    so the job remains cancellable without invalidating its own generation.
    """
    tables = (
        "source_transactions", "split_rows", "cell_state",
        "cloud_project_master", "cloud_project_profile", "cloud_vendor_master",
        "cloud_budget_rows", "cloud_project_budget_versions", "cloud_project_budget_tabs",
        "cloud_cost_code_dict", "cloud_cost_code_overrides", "cloud_project_cost_overrides",
        "cloud_contract_ledger", "cloud_contract_ledger_lines", "cloud_contract_row_overrides",
        "cloud_custom_cell_values", "cloud_off_process_cost", "cloud_off_process_payments",
        "business_financial_ledgers",
    )
    parts = [f"select '{table}' as input,count(*) as count,coalesce(sum(revision),0) as revision from {table}"
             for table in tables]
    # Preferences, permission management, diagnostics and AI request status do
    # not participate in these shared results. Their traffic must not cause a
    # financial job to roll back or consume its retry budget.
    entity_types = (
        "source_rows", "file_import", "split_row", "cell_state", "project_mapping",
        "project_master", "project_profile", "project_cost_override", "cost_code_override",
        "vendor_master", "cost_code_dict", "vendor_resolution_override",
        "flow_amount_override", "contract_ledger", "contract_ledger_line", "contract_row_override",
        "off_process_cost", "off_process_payment", "project_budget_version",
    )
    parts.append("select 'business_revisions',count(*),coalesce(sum(revision),0) from business_revisions "
                 "where coalesce(nullif(entity_type,''),case when split_part(entity_key,':',1) in ('field','collection') "
                 "then split_part(entity_key,':',2) else split_part(entity_key,':',1) end)=any(%s::text[])")
    parts.append("select 'projections',count(*),coalesce(sum(revision),0) from business_projection_revisions "
                 "where projection_key<>'project_rollup'")
    for table in ("business_flow_projection_outputs", "business_contract_rollup_outputs"):
        parts.append(f"select '{table}',count(*),coalesce(sum(output_revision),0) from {table}")
    await cur.execute(" union all ".join(parts) + " order by input", (list(entity_types),))
    return [dict(row) for row in await cur.fetchall()]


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
    """The production project job publishes its summary and sibling views together."""
    from .flow_leaf_projection import source_record_scope
    from .postgres_read_models import PostgresReadModelProvider
    from .project_rollup_jobs import _project_ids, rebuild_project_rollup
    from .supplier_scope_codes import refresh_automatic_supplier_codes

    await refresh_automatic_supplier_codes(cur)
    before = await _input_generation(cur)
    candidate_inputs_hash = canonical_content_hash([row for row in before if row["input"] in {
        "cloud_project_master", "cloud_vendor_master", "cloud_cost_code_dict"}])
    result = await rebuild_project_rollup(cur, job)
    projects = sorted(_project_ids(job))
    if source_record_scope(job) is not None:
        await cur.execute("select project_ids from business_compute_jobs where job_id=%s", (str(job["job_id"]),))
        persisted = await cur.fetchone()
        if persisted is None:
            raise ReadModelUnavailable("analysis publication lost its persisted project scope")
        projects = list(_project_ids(persisted))
    scoped_empty = source_record_scope(job) is not None and not projects
    from .ledger_comparison_refresh import refresh_ledger_comparisons

    # A foreign-project flow change can alter another project's saved ledger
    # annotations without changing that project's cost totals.
    ledger_projects = await refresh_ledger_comparisons(cur, job, input_generation=before)
    await cur.execute("select project_id from cloud_project_master where org_id='local' and coalesce(is_deleted,0)=0 "
                      "and (%s or project_id=any(%s::text[])) order by project_id",
                      (not projects and not scoped_empty, projects))
    active = [str(row["project_id"]) for row in await cur.fetchall()]
    active = sorted(set(active) | ledger_projects)
    # The rollup above has published the shared financial generation in this
    # transaction. Check global source coverage once for all of its views and
    # projects; the input-generation check below still rejects concurrent edits.
    source_coverage = await _build_with_transaction_reader(cur, lambda fetchall:
        PostgresReadModelProvider("", org_id="local", query_runner=fetchall).source_projection_coverage())
    for project_id in active:
        await publish_project_analysis(cur, org_id="local", project_id=project_id, revision=result.output_revision,
                                       candidate_inputs_hash=candidate_inputs_hash, source_coverage=source_coverage)
    # Project names are global dropdown inputs. Copy unaffected analysis rows
    # and financial facts; only their desktop candidate contract needs building.
    await cur.execute("select project.project_id from cloud_project_master project "
                      "join business_project_analysis_heads head on head.org_id=project.org_id and head.project_id=project.project_id "
                      "where project.org_id='local' and coalesce(project.is_deleted,0)=0 "
                      "and head.manifest->>'candidate_inputs_hash' is distinct from %s order by project.project_id",
                      (candidate_inputs_hash,))
    candidate_projects = [str(row["project_id"]) for row in await cur.fetchall()]
    for project_id in candidate_projects:
        await republish_project_candidates(cur, org_id="local", project_id=project_id, revision=result.output_revision,
                                            candidate_inputs_hash=candidate_inputs_hash, source_coverage=source_coverage)
    # Removed projects must not retain a readable current head.
    await cur.execute("delete from business_project_analysis_heads head where org_id='local' and not exists("
                      "select 1 from cloud_project_master project where project.org_id=head.org_id "
                      "and project.project_id=head.project_id and coalesce(project.is_deleted,0)=0)")
    await cur.execute("delete from business_project_analysis_rows rows where org_id='local' and not exists("
                      "select 1 from business_project_analysis_heads head where head.org_id=rows.org_id and head.project_id=rows.project_id)")
    if before != await _input_generation(cur):
        raise ReadModelUnavailable("analysis inputs changed during publication; retry the project job")
    return result


async def publish_project_analysis(cur, *, org_id: str, project_id: str, revision: int, candidate_inputs_hash="",
                                   source_coverage=None) -> dict:
    """Write all sibling views and switch their small head atomically.

    The caller owns the project/job serialization and transaction. Any build,
    source-generation conflict or cancellation must roll back that transaction.
    """
    from psycopg.types.json import Jsonb

    from .analysis_projections import (
        _build_cost_code_rows,
        _build_fee_category_rows,
        _build_payment_rows,
        _load_cost_scope,
        _load_payment_source_rows,
        _metadata,
    )
    from .widget_projections import payment_widget_payload

    await cur.execute("select revision from business_project_analysis_heads where org_id=%s and project_id=%s for update",
                      (org_id, project_id))
    previous = await cur.fetchone()
    if previous and int(previous["revision"]) == revision:
        await cur.execute("select manifest from business_project_analysis_heads where org_id=%s and project_id=%s", (org_id, project_id))
        return _validated_manifest((await cur.fetchone())["manifest"])
    if previous and int(previous["revision"]) > revision:
        raise ReadModelUnavailable("analysis publication revision did not advance")

    def load_scope(fetchall):
        metadata = _metadata(fetchall, org_id=org_id, view_key="cost_code", project_ids=(project_id,))
        if int(metadata["component_revisions"]["project_rollup"]) != revision:
            raise ReadModelUnavailable("analysis publication does not match the project financial revision")
        return metadata, _load_cost_scope(fetchall, org_id=org_id, project_ids=(project_id,), metadata=metadata)

    metadata, scope = await _build_with_transaction_reader(cur, load_scope)
    await cur.execute("select vendor_id,vendor_number,vendor_name,scope_of_work,scope_cost_codes,is_supplemental,retirement_notes from cloud_vendor_master "
                      "where org_id=%s and vendor_id=any(%s::text[]) and coalesce(is_deleted,0)=0",
                      (org_id, sorted({str(row.get("vendor_id")) for row in scope["flows"] if row.get("vendor_id")})))
    masters = [dict(row) for row in await cur.fetchall()]
    manifest = {"component_revisions": metadata["component_revisions"], "views": {}, "extras": {},
                "ledger_comparison_hash": scope["ledger_comparison_hash"], "candidate_inputs_hash": candidate_inputs_hash}

    async def write(view_key, variant, rows):
        # _sort_key may contain NUL separators used by the in-memory comparator;
        # stable numeric ordinals persist that order without invalid JSONB text.
        payloads = [{key: value for key, value in row.items() if key != "_sort_key"} for row in rows]
        keys = [row["row_key"] for row in payloads]
        if len(keys) != len(set(keys)):
            raise ReadModelUnavailable("analysis publication has duplicate detail identities")
        digest = canonical_content_hash(payloads)
        for offset in range(0, len(payloads), 500):
            await cur.executemany("insert into business_project_analysis_rows(org_id,project_id,revision,view_key,variant,ordinal,payload,content_hash) "
                                  "values(%s,%s,%s,%s,%s,%s,%s,%s)",
                [(org_id, project_id, revision, view_key, variant, index, Jsonb(row), canonical_content_hash(row))
                 for index, row in enumerate(payloads[offset:offset + 500], start=offset)])
        manifest["views"][view_key + (":" + variant if variant else "")] = {"row_count": len(payloads), "content_hash": digest}

    await write("cost_code", "", await _build_with_transaction_reader(cur, lambda _: _build_cost_code_rows(scope)))
    await write("fee_category", "", await _build_with_transaction_reader(cur, lambda _: _build_fee_category_rows(scope)))
    await write("supplier", "", build_subject_supplier_rows(scope, masters))
    from costflow.services.cost_summary_detail import build_cost_summary_detail

    await cur.execute("select main_living_area,main_garage_area,adu_living_area,adu_garage_area "
                      "from cloud_project_profile where org_id=%s and project_id=%s and coalesce(is_deleted,0)=0",
                      (org_id, project_id))
    await write("cost_summary_detail", "", build_cost_summary_detail(scope, dict(await cur.fetchone() or {})))
    # Reuse the retained payment chronology with the same transaction's Flow
    # leaves and off-process payment children; never add parent cost twice.
    payment_sources = await _build_with_transaction_reader(cur, lambda fetchall: _load_payment_source_rows(
        fetchall, org_id=org_id, project_ids=(project_id,), record_keys=()))
    for variant in PAYMENT_VARIANTS:
        rows = await _build_with_transaction_reader(cur, lambda _fetchall, variant=variant: _build_payment_rows(
            *payment_sources, granularity=variant, sourced_periods_only=True))
        await write("payment", variant, rows)
    for kind, builder in (
        ("contract_links", lambda fetchall: read_contract_links(fetchall, org_id=org_id, project_ids=(project_id,))),
        ("payment_widget", lambda fetchall: payment_widget_payload(fetchall, org_id=org_id, project_ids=(project_id,))),
    ):
        extra = await _build_with_transaction_reader(cur, builder)
        manifest["extras"][kind] = canonical_content_hash(extra)
        await cur.execute("insert into business_project_analysis_rows(org_id,project_id,revision,view_key,variant,ordinal,payload,content_hash) "
                          "values(%s,%s,%s,'__extras__',%s,0,%s,%s)",
                          (org_id, project_id, revision, kind, Jsonb(extra), manifest["extras"][kind]))
    after = await _build_with_transaction_reader(cur, lambda fetchall: _metadata(
        fetchall, org_id=org_id, view_key="cost_code", project_ids=(project_id,)))
    if metadata != after:
        raise ReadModelUnavailable("analysis inputs changed during publication")
    return await _publish_head(cur, org_id=org_id, project_id=project_id, revision=revision, manifest=manifest,
                               previous_revision=int(previous["revision"]) if previous else revision,
                               source_coverage=source_coverage)


async def republish_project_candidates(cur, *, org_id, project_id, revision, candidate_inputs_hash, source_coverage=None):
    """Advance dropdown dependencies without recalculating unaffected costs."""
    from copy import deepcopy

    await cur.execute("select revision,schema_version,manifest from business_project_analysis_heads "
                      "where org_id=%s and project_id=%s for update", (org_id, project_id))
    previous = await cur.fetchone()
    if previous is None or previous["schema_version"] != SCHEMA_VERSION:
        return await publish_project_analysis(cur, org_id=org_id, project_id=project_id, revision=revision,
                                               candidate_inputs_hash=candidate_inputs_hash, source_coverage=source_coverage)
    if int(previous["revision"]) >= revision:
        raise ReadModelUnavailable("candidate publication revision did not advance")
    manifest = deepcopy(_validated_manifest(previous["manifest"]))
    manifest.pop("content_hash")
    manifest["candidate_inputs_hash"] = candidate_inputs_hash
    # Project rollup copied this project's unchanged financial facts forward.
    manifest["component_revisions"]["project_rollup"] = revision
    from costflow.services.runtime_presentation import PRESENTATION_CONTRACT_VERSION

    await cur.execute("select included_terminal_jobs from business_project_runtime_snapshots "
                      "where org_id=%s and project_id=%s and revision=%s and view_key='cost_code' and contract_version=%s",
                      (org_id, project_id, int(previous["revision"]), PRESENTATION_CONTRACT_VERSION))
    coverage = await cur.fetchone()
    if coverage is None:
        raise ReadModelUnavailable("candidate publication lost its prior financial coverage")
    await cur.execute("insert into business_project_analysis_rows(org_id,project_id,revision,view_key,variant,ordinal,payload,content_hash) "
                      "select org_id,project_id,%s,view_key,variant,ordinal,payload,content_hash from business_project_analysis_rows "
                      "where org_id=%s and project_id=%s and revision=%s",
                      (revision, org_id, project_id, int(previous["revision"])))
    return await _publish_head(cur, org_id=org_id, project_id=project_id, revision=revision, manifest=manifest,
                               previous_revision=int(previous["revision"]), included_terminal_jobs=coverage["included_terminal_jobs"],
                               source_coverage=source_coverage)


async def _publish_head(cur, *, org_id, project_id, revision, manifest, previous_revision, included_terminal_jobs=None,
                        source_coverage=None):
    from psycopg.types.json import Jsonb

    manifest["content_hash"] = canonical_content_hash(manifest)
    await cur.execute("insert into business_project_analysis_heads(org_id,project_id,revision,schema_version,manifest) "
                      "values(%s,%s,%s,%s,%s) on conflict(org_id,project_id) do update set revision=excluded.revision,"
                      "schema_version=excluded.schema_version,manifest=excluded.manifest,generated_at=now()",
                      (org_id, project_id, revision, SCHEMA_VERSION, Jsonb(manifest)))
    from .project_runtime_outputs import publish_project_runtime

    await publish_project_runtime(cur, org_id=org_id, project_id=project_id, revision=revision,
        previous_revision=previous_revision,
        row_counts=[view["row_count"] for view in manifest["views"].values()], included_terminal_jobs=included_terminal_jobs,
        source_coverage=source_coverage)
    # Keep the immediately preceding published generation for in-flight pages;
    # older generations have no valid current manifest and are disposable rows.
    await cur.execute("delete from business_project_analysis_rows where org_id=%s and project_id=%s and revision<>all(%s::bigint[])",
                      (org_id, project_id, [revision, previous_revision]))
    return manifest


def read_project_analysis_page(fetchall, *, org_id, project_id, view_key, limit=100, cursor="", granularity="month", include_payment_widget=True):
    """A metadata read and an indexed page; no source queries or presentation build."""
    from .analysis_projections import _decode_cursor, _encode_cursor, _scope_hash

    if view_key not in PROJECT_ANALYSIS_VIEWS:
        raise ReadModelUnavailable("unsupported published project view")
    if granularity not in PAYMENT_VARIANTS:
        raise ValueError("payment granularity is invalid")
    variant = granularity if view_key == "payment" else ""
    heads = fetchall("select revision,schema_version,manifest,generated_at from business_project_analysis_heads "
                     "where org_id=%s and project_id=%s", (org_id, project_id))
    if len(heads) != 1 or heads[0]["schema_version"] != SCHEMA_VERSION:
        raise ReadModelUnavailable("project analysis is awaiting publication")
    head = heads[0]
    manifest = _validated_manifest(head["manifest"])
    view = manifest["views"].get(view_key + (":" + variant if variant else ""))
    if view is None:
        raise ReadModelUnavailable("project analysis variant is unavailable")
    revision = f"{SCHEMA_VERSION}:{head['revision']}:{manifest['content_hash']}"
    scope_hash = _scope_hash((project_id,), variant, ())
    key = _decode_cursor(cursor, view_key=view_key, projection_revision=revision, scope_hash=scope_hash)
    if key and (not key.isdigit() or len(key) > 12):
        raise InvalidReadModelCursor("invalid project analysis page ordinal")
    after = int(key) if key else -1
    if key and after >= int(view["row_count"]):
        raise InvalidReadModelCursor("project analysis cursor exceeds its published rows")
    count = max(1, min(int(limit), 1000))
    stored = fetchall("select ordinal,payload,content_hash from business_project_analysis_rows where org_id=%s and project_id=%s "
                      "and revision=%s and view_key=%s and variant=%s and ordinal>%s order by ordinal limit %s",
                      (org_id, project_id, int(head["revision"]), view_key, variant, after, count + 1))
    page = stored[:count]
    expected = min(count + 1, max(0, int(view["row_count"]) - after - 1))
    if len(stored) != expected or any(int(row["ordinal"]) != after + index + 1 for index, row in enumerate(stored)):
        raise ReadModelUnavailable("published project analysis page is incomplete")
    if any(canonical_content_hash(row["payload"]) != row["content_hash"] for row in stored):
        raise ReadModelUnavailable("published project analysis row hash mismatch")
    has_more = len(stored) > count
    payload = {"schema_version": "analysis_projection.v2", "view_key": view_key,
               "projection_revision": revision, "component_revisions": manifest["component_revisions"],
               "generated_at": str(head["generated_at"]), "project_ids": [project_id], "rows": [row["payload"] for row in page],
               "limit": count, "granularity": variant, "record_keys": [], "has_more": has_more,
               "next_cursor": _encode_cursor(view_key=view_key, projection_revision=revision, scope_hash=scope_hash,
                                             key=str(page[-1]["ordinal"])) if has_more else "",
               "source_complete": True, "empty_authority_verified": not page and not cursor,
               "total_count": int(view["row_count"]), "published_content_hash": view["content_hash"]}
    kind = "contract_links" if view_key == "cost_code" else "payment_widget" if view_key == "payment" and include_payment_widget else ""
    if kind:
        extras = fetchall("select payload from business_project_analysis_rows where org_id=%s and project_id=%s "
                         "and revision=%s and view_key='__extras__' and variant=%s and ordinal=0",
                         (org_id, project_id, int(head["revision"]), kind))
        if len(extras) != 1 or canonical_content_hash(extras[0]["payload"]) != manifest.get("extras", {}).get(kind):
            raise ReadModelUnavailable("published project analysis supplementary data is incomplete")
        if kind == "contract_links":
            payload[kind] = {**extras[0]["payload"], "projection_revision": revision}
        else:
            payload["widget_payload"] = extras[0]["payload"]
    payload["canonical_hash"] = canonical_content_hash(payload)
    return payload
