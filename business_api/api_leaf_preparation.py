"""Durable page-sized SplitEngine preparation, isolated from live FLOW heads."""

import asyncio
import hashlib
import json

from psycopg import sql
from psycopg.types.json import Json, Jsonb

from . import flow_leaf_projection as leaf
from .api_paged_preparation import PAGE_BYTES, PAGE_ROWS, ROW_BYTES, mapped_page, verify_mapped
from .api_source_staging import MAX_RUN_BYTES, digest, encoded
from .lark_source_identity import request_number
from .lark_source_reconciliation import _provider_token


def _source_identity(source):
    number = request_number(source.get("request_no"))
    if number:
        return ("request", number)
    provider = _provider_token(source)
    return ("provider", provider) if provider else ("fingerprint", source["record_key"])


def _ordered_speed_reconciliation_rows(sources, source_key):
    """Prove one current Speed version without discarding captured audit history."""
    from .currency import normalize_currency_mapping
    from .lark_source_identity import (
        CONFLICT,
        CONTRACT,
        PROTOCOL,
        TIMES,
        VERSIONS,
        business_signature,
        raw_values,
        select_version,
        source_versions,
    )

    if source_key != "speed_lark":
        return sources, {}
    numbers = [request_number(row.get("request_no")) for row in sources]
    numbered = [number for number in numbers if number]
    if len(numbered) != len(set(numbered)):
        raise ValueError("api_projection_duplicate_business_number")
    incoming, originals = [], {}
    for source, number in zip(sources, numbers, strict=True):
        raw = raw_values(source)
        if (not number or source.get("source_key") != source_key
                or raw.get(CONTRACT) != PROTOCOL or CONFLICT in raw or VERSIONS not in raw):
            incoming.append(source)
            continue
        versions = source_versions(source, strict_batch=True)
        if len({business_signature(version) for version in versions}) <= 1:
            incoming.append(source)
            continue
        winner = select_version(versions)
        if (winner is None or business_signature(winner) != business_signature(source)
                or raw_values(winner).get(TIMES) != raw.get(TIMES)):
            raise ValueError("api_projection_identity_conflict")
        # Reconciliation normally validates every version before coalescing.
        # Keep that independent validation even for the temporary current view.
        for version in versions:
            normalize_currency_mapping(version)
        current_raw = {key: value for key, value in raw.items() if key != VERSIONS}
        current = {**source, "raw_json": current_raw}
        incoming.append({**source, "raw_json": {**current_raw, VERSIONS: [current]}})
        originals[("request", number)] = source
    return incoming, originals


async def reconcile_complete_api_source(cur, body, changes, *, org_id,
                                        lock_rows=True, refresh_context=None):
    """Reuse the proved Speed winner without discarding its complete source history.

    The caller has already validated the complete delta inventory and hashes.
    Only the explicit backend API path uses this temporary current-row view;
    ordinary imports retain their strict same-generation conflict behavior.
    """
    from dataclasses import replace

    from .lark_source_identity import TIMES, business_signature, raw_values
    from .lark_source_reconciliation import reconcile_lark_import
    from .source_import_changes import plan_source_import_changes

    rows, originals = _ordered_speed_reconciliation_rows(body.rows, body.source_key)
    if not originals:
        return await reconcile_lark_import(
            cur, body, changes, org_id=org_id, lock_rows=lock_rows,
            refresh_context=refresh_context)
    current_body = body.model_copy(update={"rows": rows})
    resolved = []
    reconciled, conflicts, mappings = await reconcile_lark_import(
        cur, current_body, changes, org_id=org_id, lock_rows=lock_rows,
        refresh_context=refresh_context, resolved_rows=resolved)
    restored, seen = [], set()
    for source in resolved:
        identity = _source_identity(source)
        if identity in seen:
            raise ValueError("api_projection_duplicate_business_number")
        seen.add(identity)
        original = originals.get(identity)
        if original is not None:
            if (business_signature(source) != business_signature(original)
                    or raw_values(source).get(TIMES) != raw_values(original).get(TIMES)):
                raise ValueError("api_projection_identity_conflict")
            source = {**source, "raw_json": original["raw_json"]}
        restored.append(source)
    # Re-plan only accepted records, retaining conflict holds, aliases and the
    # inventory's unchanged-row count produced by the original reconciler.
    planned = await plan_source_import_changes(
        cur, body.model_copy(update={"rows": restored, "import_mode": "incremental"}))
    return replace(planned, removed_keys=reconciled.removed_keys,
                   accepted_count=reconciled.accepted_count), conflicts, mappings


async def resolve_sources(cur, sources, lease, refresh, user, *, with_changes=False):
    from .lark_source_reconciliation import reconcile_lark_import
    from .models import SourceImportRequest
    from .source_import_changes import SourceImportChanges
    from .source_refresh import ValidatedRefresh

    # This is the same cross-source identity closure reconciled below. Reject
    # oversized legacy bodies before that existing reader transfers them. The
    # caller holds a repeatable snapshot or the organization writer gate.
    provider_tokens = sorted({token for row in sources
                              if (token := _provider_token(row)) is not None})
    await cur.execute(
        """select coalesce(sum(octet_length(row_to_json(s)::text)),0) as bytes
        from source_transactions s where org_id=%s and (
          (source_key=any(%s) and lower(btrim(request_no)) in (select unnest(%s::text[])))
          or record_key in (select unnest(%s::text[]))
          or (source_key=%s and raw_json->'__api_provider_identity' in
            (select value from jsonb_array_elements(%s::jsonb))))""",
        (
            user.org_id,
            ["speed_lark", "payment_lark"],
            [request_number(row.get("request_no")) for row in sources],
            [row["record_key"] for row in sources],
            lease.source_key,
            Jsonb([list(token) for token in provider_tokens]),
        ),
    )
    if (await cur.fetchone())["bytes"] > PAGE_BYTES:
        raise ValueError("api_reconciliation_input_byte_bound")

    reconciliation_rows, originals = _ordered_speed_reconciliation_rows(sources, lease.source_key)
    body = SourceImportRequest(
        source_kind="source_rows",
        source_key=lease.source_key,
        base_revision=lease.base_revision,
        rows=reconciliation_rows,
        import_mode="incremental",
    )
    head = await refresh._head(cur, user.org_id, lease.source_key)
    await cur.execute("select to_regclass('business_api_flow_ownership') as relation")
    restorable = set()
    if (await cur.fetchone())["relation"] is not None:
        await cur.execute(
            "select s.record_key from source_transactions s join business_api_flow_ownership o "
            "using(org_id,source_key,record_key) join business_api_capture_runs r on r.run_id=o.suspended_by "
            "join business_source_content_fingerprints f on f.org_id=s.org_id and f.source_key=s.source_key and f.record_key=s.record_key "
            "where s.source_key=%s and s.record_key=any(%s) and s.is_deleted=1 "
            "and not o.active and o.api_created and r.state='source_committed' and r.replay_origin is not null "
            "and f.source_xmin=s.xmin::text and f.content_hash=o.source_fingerprint",
            (lease.source_key, [source["record_key"] for source in sources]),
        )
        restorable = {item["record_key"] for item in await cur.fetchall()}
    resolved = []
    changes, conflicts, _ = await reconcile_lark_import(
        cur,
        body,
        SourceImportChanges([], [], len(sources)),
        org_id=user.org_id,
        lock_rows=False,
        refresh_context=ValidatedRefresh(head, lease),
        resolved_rows=resolved,
        restorable_keys=restorable,
    )
    if conflicts or changes.removed_keys or len(resolved) != len(sources):
        raise ValueError("api_projection_identity_conflict")
    by_identity = {_source_identity(source): source for source in resolved}
    if len(by_identity) != len(sources):
        raise ValueError("api_projection_duplicate_business_number")
    ordered = [by_identity[_source_identity(source)] for source in sources]
    if originals:
        from .lark_source_identity import TIMES, business_signature, raw_values
        from .source_import_changes import plan_source_import_changes

        restored = []
        for source in ordered:
            original = originals.get(_source_identity(source))
            if original is not None:
                if (business_signature(source) != business_signature(original)
                        or raw_values(source).get(TIMES) != raw_values(original).get(TIMES)):
                    raise ValueError("api_projection_identity_conflict")
                source = {**source, "raw_json": original["raw_json"]}
            restored.append(source)
        ordered = restored
        # The legacy planner saw the temporary current view. Compare the full
        # restored evidence in the same snapshot before recording fingerprints.
        changes = await plan_source_import_changes(cur, body.model_copy(update={"rows": ordered}))
    decisions = [
        (old["record_key"], new["record_key"], str(new.get("source_record_id") or ""))
        for old, new in zip(sources, ordered, strict=True)
    ]
    return (ordered, decisions, changes) if with_changes else (ordered, decisions)


def require_bounded_expansion(source, saved_rows=()):
    """Reject exceptional fan-out before allocating its SplitRow tree.

    These are capacity guards, never a truncation or a different split rule.
    Include raw_json fallbacks exactly as the existing Record adapter does.
    """
    record = leaf._record_from_source(source)
    tokens = max(
        str(record.get(field) or "").count("|") + 1
        for field in ("sw_project_addr", "sw_cost_code", "flow_split_amount", "desc_details")
    )
    if tokens > 256 or len(saved_rows) > 512:
        raise ValueError("api_projection_record_expansion_bound")
    # Conservative allocation admission; encoded COPY has its own exact limit.
    saved_bytes = len(json.dumps(saved_rows, ensure_ascii=False, default=str).encode("utf-8"))
    source_bytes = len(json.dumps(source, ensure_ascii=False, default=str).encode("utf-8"))
    if source_bytes * (tokens + 1) + saved_bytes > PAGE_BYTES:
        raise ValueError("api_projection_record_expansion_bound")


def bounded_projection(payload):
    """Encode one source at a time, admitting each result to the page budget."""
    automatic, manual, inputs, manual_rows = payload
    engine = inputs[-2]
    batches, rows, size = [], 0, 0
    for selected, projector in (
        (automatic, leaf._project_automatic_copy_chunk),
        (manual, leaf._project_manual_copy_chunk),
    ):
        for entry in selected:
            saved = manual_rows.get(entry[0], ())
            require_bounded_expansion(entry[1], saved)
            part_inputs = ([entry], *inputs)
            if projector is leaf._project_manual_copy_chunk:
                part_inputs = (*part_inputs, {entry[0]: saved})
            try:
                part = projector(part_inputs, max_rows=5000 - rows, max_bytes=PAGE_BYTES - size)
            finally:
                # This is a private, calculation-only engine. Keep authority
                # indexes but release installed rows after EACH record, even
                # when encoding fails. Desktop/shared engines are untouched.
                engine.rows_by_record.clear()
                engine.all_rows.clear()
            rows += part.row_count
            size += sum(map(len, part.chunks))
            if rows > 5000 or size > PAGE_BYTES:
                raise ValueError("api_projection_page_bound")
            batches.append(part)
    return batches


async def persist_candidates(cur, batches):
    # COPY cannot target an RLS table. One private page is copied, then the
    # ordinary INSERT enforces the durable destination's constraints/policies.
    await cur.execute(
        "create temporary table costflow_api_leaf_stage "
        "(like business_api_leaf_candidates including defaults) on commit drop"
    )
    count = await leaf._persist_leaf_rows(
        cur, [], copy_batches=tuple(batches), table_name="pg_temp.costflow_api_leaf_stage"
    )
    await cur.execute(
        "insert into business_api_leaf_candidates select * from pg_temp.costflow_api_leaf_stage"
    )
    await cur.execute("drop table pg_temp.costflow_api_leaf_stage")
    return count


async def input_fence(cur, *, schema=None):
    """Whole-organization preparation observes every existing input/version key.

    Comparing the complete set also detects newly introduced scoped keys. The
    final installer must take the existing organization writer gate BEFORE this
    comparison. This receipt alone never grants publication authority.
    """
    tables = [
        sql.Identifier(schema, name) if schema else sql.Identifier(name)
        for name in (
            "business_revisions",
            "business_dependency_revisions",
            "business_projection_revisions",
        )
    ]
    await cur.execute(
        sql.SQL("""select encode(sha256(convert_to(coalesce(string_agg(value,E'\\n' order by value),''),'UTF8')),'hex') as hash
      from (select jsonb_build_array('input',entity_key,revision)::text as value from {}
        union all select jsonb_build_array('dependency',scope_key,revision)::text
          from {} where org_id='local'
        union all select jsonb_build_array('projection',projection_key,revision)::text
          from {}) versions""").format(*tables)
    )
    return (await cur.fetchone())["hash"]


async def require_bounded_manual_inputs(cur, sources):
    """Check the legacy key/id lookup closure before reading any tree bodies.

    Caller uses one repeatable-read transaction for this check and _manual_rows,
    so a concurrent edit cannot replace a checked small body with a large one.
    PostgreSQL computes sizes; only the aggregate is transferred to Python.
    """
    keys = [source["record_key"] for source in sources]
    ids = [leaf.record_id_for_key(key) for key in keys]
    await cur.execute(
        """with parents as materialized (
          select distinct record_key,record_id from split_rows where org_id='local'
          and (record_key=any(%s) or record_id=any(%s))
        ), bodies as (
          select item.record_key,item.record_id,octet_length(to_jsonb(item)::text) as bytes
          from split_rows item where item.org_id='local'
          and (item.record_key in (select btrim(record_key) from parents where btrim(record_key)<>'')
            or item.record_id in (select record_id from parents where record_id>0))
        ), per_parent as (
          select record_key,record_id,count(*) as n,sum(bytes) as bytes
          from bodies group by record_key,record_id
        ) select coalesce(sum(n),0) as rows,coalesce(sum(bytes),0) as bytes,
          coalesce(max(n),0) as per_parent from per_parent""",
        (keys, ids),
    )
    bounds = await cur.fetchone()
    if bounds["rows"] > 5000 or bounds["bytes"] > PAGE_BYTES or bounds["per_parent"] > 512:
        raise ValueError("api_projection_manual_input_bound")


async def candidate_digest(cur, revision):
    sha, count, last = hashlib.sha256(), 0, ("", "")
    while True:
        await cur.execute(
            """select record_key,row_id,
          encode(sha256(convert_to(row_to_json(item)::text,'UTF8')),'hex') as hash
          from business_api_leaf_candidates item where output_revision=%s
          and (record_key,row_id)>(%s,%s) order by record_key,row_id limit %s""",
            (revision, *last, PAGE_ROWS),
        )
        rows = await cur.fetchall()
        if not rows:
            return count, sha.hexdigest()
        for row in rows:
            sha.update(encoded([row["record_key"], row["row_id"], row["hash"]]))
        count += len(rows)
        last = rows[-1]["record_key"], rows[-1]["row_id"]


async def identity_digest(cur, revision):
    sha, count, last = hashlib.sha256(), 0, ""
    while True:
        await cur.execute(
            "select mapped_key,record_key,source_record_id,resolved_hash,resolved_bytes,source_fingerprint,source_changed, "
            "encode(sha256(convert_to(resolved_values::text,'UTF8')),'hex') as actual_hash, "
            "octet_length(resolved_values::text) as actual_bytes from business_api_identity_decisions "
            "where candidate_revision=%s and mapped_key>%s order by mapped_key limit %s",
            (revision, last, PAGE_ROWS),
        )
        rows = await cur.fetchall()
        if not rows:
            return count, sha.hexdigest()
        for row in rows:
            if (
                row["resolved_hash"] != row["actual_hash"]
                or row["resolved_bytes"] != row["actual_bytes"]
            ):
                raise ValueError("api_resolved_source_changed")
            sha.update(
                encoded(
                    [
                        row[key]
                        for key in (
                            "mapped_key",
                            "record_key",
                            "source_record_id",
                            "resolved_hash",
                            "resolved_bytes",
                            "source_fingerprint",
                            "source_changed",
                        )
                    ]
                )
            )
        count += len(rows)
        last = rows[-1]["mapped_key"]


async def authority_rows(cur):
    return {
        "projects": await leaf._project_authority_rows(cur),
        "codes": await leaf._cost_code_rows(cur),
        "vendors": await leaf._vendor_authority_rows(cur),
        "contracts": await leaf._contract_authority_rows(cur),
    }


def authority_hash(rows):
    return digest(json.loads(json.dumps(rows, default=str, sort_keys=True)))


async def retained_page(cur, source_keys, revision, last, *, compensation=False):
    """Page the still-live rows absent from capture; absence never deletes them."""
    ownership = """not exists(select 1 from business_api_flow_ownership o
        where o.org_id=s.org_id and o.source_key=s.source_key and o.record_key=s.record_key
          and o.active and o.api_created)""" if compensation else "true"
    await cur.execute(
        """with keys as materialized (
          select s.source_key,s.record_key,octet_length(row_to_json(s)::text) as bytes
          from source_transactions s where s.source_key=any(%s) and coalesce(s.is_deleted,0)=0
          and (s.source_key,s.record_key)>(%s,%s)
          and not exists(select 1 from business_api_identity_decisions d
            where d.candidate_revision=%s and d.record_key=s.record_key)
          and """ + ownership + """
          order by s.source_key,s.record_key limit %s
        ), bounded as (select *,sum(bytes) over(order by source_key,record_key) as total from keys)
        select source_key,record_key,bytes from bounded k
        where k.total<=%s or k.total=k.bytes order by k.source_key,k.record_key""",
        (list(source_keys), *last, revision, PAGE_ROWS, PAGE_BYTES),
    )
    keys = await cur.fetchall()
    if any(row["bytes"] > PAGE_BYTES for row in keys):
        raise ValueError("api_retained_page_byte_bound")
    if not keys:
        return []
    await cur.execute(
        "select s.* from source_transactions s join unnest(%s::text[],%s::text[]) "
        "k(source_key,record_key) using(source_key,record_key) order by s.source_key,s.record_key",
        ([row["source_key"] for row in keys], [row["record_key"] for row in keys]),
    )
    rows = [dict(row) for row in await cur.fetchall()]
    if sum(len(json.dumps(row, default=str).encode()) for row in rows) > PAGE_BYTES:
        raise ValueError("api_retained_page_byte_bound")
    return rows


async def prepare_leaves(
    stage, run, *, user, session_id, authority=None, retained_source_keys=(), progress=None
):
    selected_authority = authority_hash(authority) if authority is not None else ""
    retained_source_keys = tuple(sorted(retained_source_keys))
    preparation_key = digest(["resolved-source.v1", selected_authority, retained_source_keys])
    async with stage.pool.connection() as conn:
        async with conn.cursor() as cur:
            row, lease = await stage._load(cur, run, user=user, session_id=session_id, active=True)
            manifest = row["normalized_manifest"]
            if not manifest or manifest.get("state") != "mapped":
                raise ValueError("api_flow_requires_mapped_pages")
            if manifest.get("replay_origin") != row.get("replay_origin"):
                raise ValueError("api_compensation_origin_changed")
            if manifest["capture_hash"] != digest(
                {"definition": row["definition"], "manifest": row["manifest"]}
            ):
                raise ValueError("api_mapped_capture_changed")
            fence = await input_fence(cur)
            mapped_hash = digest(manifest)
            await cur.execute(
                "select manifest,candidate_revision from business_api_projection_preparations "
                "where run_id=%s and state='prepared' and input_fence=%s and mapped_hash=%s "
                "and coalesce(manifest->>'preparation_key','')=%s "
                "order by candidate_revision desc limit 1",
                (lease.run_id, fence, mapped_hash, preparation_key),
            )
            previous = await cur.fetchone()
            if previous:
                saved = previous["manifest"]
                await verify_mapped(cur, lease.run_id, manifest)
                if (await candidate_digest(cur, previous["candidate_revision"])) != (
                    saved["rows"],
                    saved["content_hash"],
                ):
                    raise ValueError("api_projection_candidate_changed")
                if (await identity_digest(cur, previous["candidate_revision"])) != (
                    saved["sources"],
                    saved["identity_hash"],
                ):
                    raise ValueError("api_projection_identity_changed")
                return saved
            await cur.execute(
                "update business_api_projection_preparations set state='superseded' "
                "where run_id=%s and state='preparing'",
                (lease.run_id,),
            )
            await cur.execute(
                "insert into business_api_projection_preparations(org_id,run_id,input_fence,mapped_hash) "
                "values(%s,%s,%s,%s) returning candidate_revision",
                (user.org_id, lease.run_id, fence, mapped_hash),
            )
            revision = (await cur.fetchone())["candidate_revision"]
            selected = authority if authority is not None else await authority_rows(cur)
            projects, codes, vendors, contracts = (
                selected[key] for key in ("projects", "codes", "vendors", "contracts")
            )
    _, identities = leaf._project_recognition_authority_from_rows(projects)
    engine, resolver = leaf._projection_engine_from_rows(
        project_rows=projects, cost_code_rows=codes, vendor_rows=vendors, contract_rows=contracts
    )
    count = persisted = max_rows = max_bytes = projection_bytes = resolved_bytes = 0
    last, retained_last, reading_retained, retained_count = "", ("", ""), False, 0

    async def require_current(cur):
        current, _ = await stage._load(cur, run, user=user, session_id=session_id, active=True)
        if digest(current["normalized_manifest"]) != mapped_hash or await input_fence(cur) != fence:
            raise ValueError("api_projection_inputs_changed")
        await cur.execute(
            "select state from business_api_projection_preparations where candidate_revision=%s for update",
            (revision,),
        )
        if (await cur.fetchone())["state"] != "preparing":
            raise ValueError("api_projection_attempt_superseded")

    try:
        while True:
            if progress is not None:
                await progress()
            async with stage.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("set transaction isolation level repeatable read")
                    from .hot_read_snapshot import protect_hot_snapshot_async

                    await protect_hot_snapshot_async(cur)
                    await require_current(cur)
                    mapped = [] if reading_retained else await mapped_page(cur, lease.run_id, last)
                    if not mapped:
                        reading_retained = True
                        sources = await retained_page(
                            cur, retained_source_keys, revision, retained_last,
                            compensation=bool(row.get("replay_origin")),
                        )
                        if not sources:
                            break
                        decisions = []
                        retained_last = sources[-1]["source_key"], sources[-1]["record_key"]
                    else:
                        sources = [dict(item["values"]) for item in mapped]
                        sources, decisions, changes = await resolve_sources(
                            cur, sources, lease, stage.refresh, user, with_changes=True
                        )
                        from .source_import_changes import (
                            _flow_raw_json_payload,
                            source_content_hash,
                        )

                        # Match the writer's PostgreSQL JSONB representation
                        # before hashing (exponents and negative zero can change
                        # Python numeric types on readback). Original capture
                        # bytes stay in resolved_values; this is fingerprint only.
                        if sum(len(encoded(source)) for source in sources) > PAGE_BYTES:
                            raise ValueError("api_resolved_page_byte_bound")
                        await cur.execute(
                            "with items as (select value,n,octet_length(value::text) as bytes "
                            "from jsonb_array_elements(%s::jsonb) with ordinality item(value,n)) "
                            "select case when max(bytes) over()<=%s and sum(bytes) over()<=%s "
                            "then value end as raw from items order by n",
                            (
                                Json(
                                    [
                                        _flow_raw_json_payload(source.get("raw_json"), source)
                                        for source in sources
                                    ]
                                ),
                                ROW_BYTES,
                                PAGE_BYTES,
                            ),
                        )
                        persisted_raw = [item["raw"] for item in await cur.fetchall()]
                        if any(raw is None for raw in persisted_raw):
                            raise ValueError("api_resolved_jsonb_byte_bound")

                        changed_keys = {item["record_key"] for item in changes.changed_rows}
                        prepared = []
                        for source, decision, raw in zip(
                            sources, decisions, persisted_raw, strict=True
                        ):
                            blob = encoded(source)
                            if len(blob) > ROW_BYTES:
                                raise ValueError("api_resolved_source_byte_bound")
                            prepared.append(
                                (
                                    *decision,
                                    Json(
                                        json.loads(blob),
                                        dumps=lambda value: encoded(value).decode("utf-8"),
                                    ),
                                    hashlib.sha256(blob).hexdigest(),
                                    len(blob),
                                    source_content_hash(
                                        source | {"raw_json": raw}, lease.source_key
                                    ),
                                    source["record_key"] in changed_keys,
                                )
                            )
                        if sum(item[5] for item in prepared) > PAGE_BYTES:
                            raise ValueError("api_resolved_page_byte_bound")
                        resolved_bytes += sum(item[5] for item in prepared)
                        if resolved_bytes > MAX_RUN_BYTES:
                            raise ValueError("api_resolved_run_byte_bound")
                        decisions = prepared
                    sources = await leaf._apply_source_overrides(cur, sources)
                    from .supplier_retirement import attach_retained_recognition

                    sources = await attach_retained_recognition(cur, sources)
                    await require_bounded_manual_inputs(cur, sources)
                    manual_by_key, manual_by_id = await leaf._manual_rows(cur, sources=sources)
            automatic, manual, manual_rows = [], [], {}
            for index, source in enumerate(sources):
                record = leaf._record_from_source(source)
                saved = manual_by_key.get(record.record_key) or manual_by_id.get(record.record_id)
                if saved and leaf._reuse_persisted_tree(source, saved):
                    manual.append((index, source))
                    manual_rows[index] = leaf._pack_manual_projection_rows(saved)
                else:
                    automatic.append((index, source))
            inputs = (projects, codes, vendors, contracts, identities, revision, engine, resolver)
            # Existing shield/drain lifecycle prevents orphan calculation threads
            # when cancellation rolls back preparation or a retry starts.
            batches = await leaf._run_inline_projection_chunk(
                (automatic, manual, inputs, manual_rows), projector=bounded_projection
            )
            page_rows = sum(part.row_count for part in batches)
            page_bytes = sum(sum(map(len, part.chunks)) for part in batches)
            if page_rows > 5000 or page_bytes > PAGE_BYTES:
                raise ValueError("api_projection_page_bound")
            projection_bytes += page_bytes
            if projection_bytes > MAX_RUN_BYTES:
                raise ValueError("api_projection_run_byte_bound")
            async with stage.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await require_current(cur)
                    from .api_storage_admission import admit_storage

                    await admit_storage(cur, kind="capture", owner_id=str(lease.run_id))
                    if decisions:
                        await cur.executemany(
                            "insert into business_api_identity_decisions "
                            "(candidate_revision,org_id,mapped_key,record_key,source_record_id,resolved_values,resolved_hash,resolved_bytes,source_fingerprint,source_changed) "
                            "values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            [(revision, user.org_id, *decision) for decision in decisions],
                        )
                    persisted += await persist_candidates(cur, batches)
            if reading_retained:
                retained_count += len(sources)
            else:
                count += len(sources)
            max_rows, max_bytes = max(max_rows, page_rows), max(max_bytes, page_bytes)
            if mapped:
                last = mapped[-1]["record_key"]
        async with stage.pool.connection() as conn:
            async with conn.cursor() as cur:
                await require_current(cur)
                await verify_mapped(cur, lease.run_id, manifest)
                actual_count, sha = await candidate_digest(cur, revision)
                identity_count, identity_sha = await identity_digest(cur, revision)
                if (
                    count != manifest["count"]
                    or actual_count != persisted
                    or identity_count != count
                ):
                    raise ValueError("api_projection_count_mismatch")
                from .api_source_sets import flow_withdrawals

                withdrawals = await flow_withdrawals(
                    cur, source=lease.source_key, revision=revision,
                    replay_origin=row.get("replay_origin"),
                )
                from .api_source_set_replay import seal_members

                await cur.execute("select to_regclass('business_api_source_set_members') as relation")
                source_set = (
                    await seal_members(cur, revision=revision, run_id=lease.run_id)
                    if (await cur.fetchone())["relation"] is not None else None
                )
                result = {
                    "candidate_revision": revision,
                    "sources": count,
                    "rows": persisted,
                    "content_hash": sha,
                    "max_page_rows": max_rows,
                    "max_page_bytes": max_bytes,
                    "encoded_bytes": projection_bytes,
                    "resolved_bytes": resolved_bytes,
                    "input_fence": fence,
                    "mapped_hash": mapped_hash,
                    "identity_hash": identity_sha,
                    "authority_hash": selected_authority,
                    "preparation_key": preparation_key,
                    "retained_sources": retained_count,
                    "retained_source_keys": list(retained_source_keys),
                    "withdrawals": withdrawals,
                    "source_set": source_set,
                }
                await cur.execute(
                    "update business_api_projection_preparations set state='prepared',manifest=%s "
                    "where candidate_revision=%s",
                    (Jsonb(result), revision),
                )
                return result
    except BaseException as error:
        state = (
            "cancelled"
            if isinstance(error, asyncio.CancelledError)
            else "superseded"
            if str(error) in {"api_projection_inputs_changed", "api_projection_attempt_superseded"}
            else "failed"
        )
        async with stage.pool.connection() as conn:
            await conn.execute(
                "update business_api_projection_preparations set state=%s "
                "where candidate_revision=%s and state='preparing'",
                (state, revision),
            )
        raise
