"""Atomic financial publication without copying unchanged project bodies."""

import hashlib
import json

from psycopg.types.json import Jsonb

from .change_events import canonical_content_hash
from .postgres_bulk import execute_values
from .project_grouping import project_directory_sql

REFERENCE_HASH_SCHEMA = "project_refs.v1"


def reference_content_hash(entries):
    return canonical_content_hash({"schema": REFERENCE_HASH_SCHEMA, "projects": [
        {"project_id": project, "financial_revision": entries[project]["financial_revision"],
         "financial_hash": entries[project]["financial_hash"],
         "presentation_hash": entries[project].get("presentation_hash")}
        for project in sorted(entries)]})


async def _load_prior_values(cur, org_id, output_revision, prior, projects):
    selected = sorted(set(projects) & prior.keys())
    if not selected:
        return
    await cur.execute("select publication.project_id,version.values as base_values,presentation.values as presentation_values,"
        "business_project_financial_display(version.values,presentation.values) as values "
        "from business_project_financial_publications publication join business_project_financial_versions version "
        "using(org_id,project_id,financial_revision) left join business_project_financial_presentations presentation "
        "on presentation.org_id=publication.org_id and presentation.content_hash=publication.presentation_hash "
        "where publication.org_id=%s and publication.output_revision=%s and publication.project_id=any(%s::text[])",
        (org_id, output_revision, selected))
    rows = await cur.fetchall()
    if len(rows) != len(selected):
        raise RuntimeError("financial version baseline is incomplete")
    for row in rows:
        entry = prior[row["project_id"]]
        if canonical_content_hash(row["base_values"]) != entry["financial_hash"]:
            raise RuntimeError("financial version body hash mismatch")
        if entry.get("presentation_hash") is not None and (
                row["presentation_values"] is None
                or canonical_content_hash(row["presentation_values"]) != entry["presentation_hash"]):
            raise RuntimeError("financial presentation body hash mismatch")
        entry["values"] = row["values"]


async def _admitted_raw_financial_groups(cur, job_id, missing):
    """Verify a vanished raw group against its durable import or system recovery admission."""
    await cur.execute("""select wanted.id as project_id from business_compute_jobs j
        join business_mutations a using(audit_id,operation_id)
        join business_compute_jobs supplier on (supplier.audit_id,supplier.operation_id,supplier.source_key,supplier.source_batch_id)
            =(j.audit_id,j.operation_id,j.source_key,j.source_batch_id)
            and supplier.job_type='recalculate_supplier_rollups' and supplier.status='succeeded'
            and supplier.cancel_requested_at is null and supplier.project_ids=j.project_ids
            and supplier.request_scope->'source_records'=j.request_scope->'source_records'
        join business_supplier_rollup_outputs receipt on receipt.job_id=supplier.job_id
            and receipt.output_revision=supplier.output_revision and receipt.job_type=supplier.job_type
            and receipt.project_ids=supplier.project_ids
        cross join unnest(%s::text[]) wanted(id)
        where j.job_id=%s and j.job_type='recalculate_project_rollups' and j.cancel_requested_at is null
            and a.operation='import' and a.entity_type='source_rows' and a.entity_id=j.source_key
            and a.payload->>'source_batch_id'=j.source_batch_id and jsonb_array_length(j.request_scope->'source_records')>0
            and a.payload#>'{source_import_response,response,queued_jobs}' @> jsonb_build_array(
                jsonb_build_object('job_id',j.job_id,'job_type',j.job_type,'source_batch_id',j.source_batch_id),
                jsonb_build_object('job_id',supplier.job_id,'job_type',supplier.job_type,'source_batch_id',j.source_batch_id))
            and receipt.project_ids ? wanted.id
        union all
        select wanted.id from business_compute_jobs j
        join business_mutations a using(audit_id,operation_id)
        cross join unnest(%s::text[]) wanted(id)
        where j.job_id=%s and j.job_type='recalculate_project_rollups' and j.cancel_requested_at is null
          and a.operation='bootstrap' and a.entity_type='compute_projection' and a.user_id='system:projection-bootstrap'
          and j.project_ids=jsonb_build_array(wanted.id) and j.request_scope->'write_project_ids'=j.project_ids
          and j.request_scope->'comparison_project_ids'=j.project_ids and j.request_scope->'bootstrap'='true'::jsonb
          and a.payload->'recovery_targets' ? (j.request_scope->>'recovery_target')
          and j.idempotency_key=j.operation_id||':'||j.job_type||':'||(j.request_scope->>'recovery_target')
        """, (missing, job_id, missing, job_id))
    return {row["project_id"] for row in await cur.fetchall()}


async def publish_versions(cur, *, job_id, prepared, seals, current_revision, output_revision, seal_page_bytes=None):
    org_id = "local"
    await cur.execute("select storage_schema,row_count,content_hash,content_hash_schema from business_project_rollup_outputs "
                      "where output_revision=%s", (current_revision,))
    prior_output = await cur.fetchone()
    prior = {}
    legacy_versions, presentations = [], {}
    if prior_output and prior_output["storage_schema"] == "project_versions.v1":
        await cur.execute("select publication.project_id,publication.financial_revision,publication.input_hash,"
            "publication.presentation_hash,version.content_hash as financial_hash "
            "from business_project_financial_publications publication join business_project_financial_versions version "
            "using(org_id,project_id,financial_revision) "
            "where publication.org_id=%s and output_revision=%s",
            (org_id, current_revision))
        prior = {row["project_id"]: dict(row) for row in await cur.fetchall()}
        await _load_prior_values(cur, org_id, current_revision, prior,
            prior if prior_output["content_hash_schema"] == "project_values.v1" else prepared.values_by_project)
    elif current_revision:
        # One-time conversion of the latest old output; old historical rows stay
        # untouched. Subsequent publications copy only the small version map.
        await cur.execute("select project_id,values,input_proof,input_hash from business_project_financial_snapshot_read "
                          "where org_id=%s and output_revision=%s", (org_id, current_revision))
        for row in await cur.fetchall():
            entry = dict(row)
            entry["financial_revision"] = int(entry["values"].get("financial_output_revision") or current_revision)
            legacy_versions.append(entry)
            prior[entry["project_id"]] = entry
    hidden_genesis = prepared.hidden_only and current_revision == 0 and not prepared.values_by_project
    if (prepared.copy_forward and prior_output is None and not hidden_genesis) or (prior_output and len(prior) != prior_output["row_count"]):
        raise RuntimeError("financial version copy-forward requires a complete prior output")
    if prior_output:
        if prior_output["content_hash_schema"] == REFERENCE_HASH_SCHEMA:
            digest = reference_content_hash(prior)
        else:
            digest = canonical_content_hash([{"project_id": key, "values": prior[key]["values"]} for key in sorted(prior)])
        if digest != prior_output["content_hash"]:
            raise RuntimeError("financial version baseline content hash mismatch")
    # Validate historical bytes before adding the explicit independent version.
    # Older snapshots legitimately lack this field; their stored hash remains
    # authoritative and their immutable history must not be rewritten.
    for entry in legacy_versions:
        entry["values"] = {**entry["values"], "financial_output_revision": entry["financial_revision"]}
        entry["financial_hash"] = canonical_content_hash(_financial_body(entry["values"]))
        presentation = _presentation(entry["values"])
        entry["presentation_hash"] = canonical_content_hash(presentation)
        presentations[entry["presentation_hash"]] = presentation
    merged = dict(prior) if prepared.project_ids or prepared.copy_forward else {}
    # A scoped tombstone has no new financial values. Retire only its current
    # publication pointer, never the immutable financial/audit history. The
    # caller holds the same dependency guard used to validate preparation.
    omitted = sorted(set(prepared.project_ids) - set(prepared.values_by_project))
    if omitted:
        await cur.execute("select project_id from cloud_project_master where org_id=%s "
                          "and project_id=any(%s::text[]) and coalesce(is_deleted,0)<>0",
                          (org_id, omitted))
        retired = {row["project_id"] for row in await cur.fetchall()}
        # Raw groups have no master tombstone. Only retire a previously
        # published raw bucket once its last active leaf/contract disappears.
        raw_omitted = [project for project in omitted if project.startswith("raw:")]
        if raw_omitted:
            await cur.execute(f"select project_id from {project_directory_sql()} project where org_id=%s "
                              "and project_id=any(%s::text[]) and coalesce(is_deleted,0)=0",
                              (org_id, raw_omitted))
            active_raw = {row["project_id"] for row in await cur.fetchall()}
            absent = set(raw_omitted) - active_raw
            retired.update(absent.intersection(prior))
            earlier = sorted(absent.difference(prior))
            if earlier:
                # Another committed publication can retire this raw bucket while
                # its original scoped job is queued. Require an actual older
                # published reference before treating that retirement as settled.
                await cur.execute("""select id as project_id from unnest(%s::text[]) wanted(id)
                    where exists(select 1 from business_project_financial_publications p
                        join business_project_rollup_outputs o using(output_revision)
                        where p.org_id=%s and p.project_id=wanted.id and p.output_revision<%s)""",
                    (earlier, org_id, current_revision))
                retired.update(row["project_id"] for row in await cur.fetchall())
                unsettled = sorted(set(earlier) - retired)
                if unsettled:
                    retired.update(await _admitted_raw_financial_groups(cur, job_id, unsettled))
        if retired != set(omitted):
            raise RuntimeError("scoped financial publication omitted an active or unknown project")
        for project_id in retired:
            merged.pop(project_id, None)
    records = [(entry, True, None) for entry in legacy_versions]
    for project_id, computed in prepared.values_by_project.items():
        previous = prior.get(project_id)
        same = previous is not None and _business_values(previous["values"]) == _business_values(computed)
        if not prepared.financial_changed and not same:
            raise RuntimeError("note-only publication changed financial facts")
        revision = previous["financial_revision"] if same else output_revision
        values = {**computed, "financial_output_revision": revision}
        seal = (seals or {}).get(project_id)
        proof, input_hash = (seal["proof"], seal["hash"]) if seal else (None, None)
        entry = {"project_id": project_id, "financial_revision": revision, "values": values,
                 "input_proof": proof, "input_hash": input_hash,
                 "financial_hash": previous["financial_hash"] if same else canonical_content_hash(_financial_body(values))}
        presentation = _presentation(values)
        entry["presentation_hash"] = canonical_content_hash(presentation)
        presentations[entry["presentation_hash"]] = presentation
        records.append((entry, not same, seal.get("encoded_bytes") if seal else 0))
        merged[project_id] = entry
    page, page_bytes = [], 0
    for record in records:
        size = record[2]
        # A converted historical proof has no prepared length. Give it the
        # entire byte allowance and check its actual size when encoding it.
        charge = (seal_page_bytes if size is None else size) or 0
        if page and (len(page) == 100 or (seal_page_bytes is not None and page_bytes + charge > seal_page_bytes)):
            await _write_financial_page(cur, org_id, page, seal_page_bytes)
            page, page_bytes = [], 0
        page.append(record)
        page_bytes += charge
    if page:
        await _write_financial_page(cur, org_id, page, seal_page_bytes)
    # Immutable mappings contain no financial body. Heads only change for
    # changed financial versions; proof-only publication uses its seal reference.
    mappings, heads = [], []
    for project_id in sorted(merged):
        entry = merged[project_id]
        mappings.append((org_id, output_revision, project_id, entry["financial_revision"], entry.get("input_hash"),
                         entry.get("presentation_hash")))
        if (not prior_output or prior_output["storage_schema"] != "project_versions.v1"
                or project_id not in prior or prior[project_id]["financial_revision"] != entry["financial_revision"]):
            heads.append((org_id, project_id, entry["financial_revision"]))
    await _insert_batches(cur, "insert into business_project_financial_presentations(org_id,content_hash,values) values{values} "
        "on conflict(org_id,content_hash) do nothing",
        [(org_id, digest, Jsonb(value)) for digest, value in presentations.items()], 3)
    await _insert_batches(cur, "insert into business_project_financial_publications "
        "(org_id,output_revision,project_id,financial_revision,input_hash,presentation_hash) values{values}", mappings, 6)
    await _insert_batches(cur, "insert into business_project_financial_heads(org_id,project_id,financial_revision) values{values} "
        "on conflict(org_id,project_id) do update set financial_revision=excluded.financial_revision "
        "where business_project_financial_heads.financial_revision<>excluded.financial_revision", heads, 3)
    await cur.execute("delete from business_project_financial_heads where org_id=%s and project_id<>all(%s::text[])",
                      (org_id, sorted(merged)))
    digest = reference_content_hash(merged)
    await cur.execute("update business_projection_revisions set revision=%s,updated_at=now() "
        "where projection_key='project_rollup' and revision=%s", (output_revision, current_revision))
    if cur.rowcount != 1:
        raise RuntimeError("stale financial publication cannot advance the current pointer")
    await cur.execute("insert into business_project_rollup_outputs "
        "(output_revision,job_id,job_type,project_ids,row_count,content_hash,storage_schema,content_hash_schema) "
        "values(%s,%s,'recalculate_project_rollups',%s,%s,%s,'project_versions.v1','project_refs.v1')",
        (output_revision, job_id, Jsonb(sorted(merged)), len(merged), digest))
    return len(merged)


def _business_values(values):
    return {key: value for key, value in _financial_body(values).items() if key != "financial_output_revision"}


_SUMMARY_DISPLAY_FIELDS = ("summary_pending_cost_note", "summary_project_type", "summary_cost_owner", "summary_show_in_cost_summary")


_NOTE_FIELDS = frozenset({"pending_remark", "pending_remark_override_value", "pending_remark_override_revision"})


def _financial_body(values):
    body = {key: value for key, value in values.items() if key not in _SUMMARY_DISPLAY_FIELDS}
    if isinstance(body.get("financial_by_cost_code"), list):
        body["financial_by_cost_code"] = [
            {key: value for key, value in fact.items() if key not in _NOTE_FIELDS}
            for fact in body["financial_by_cost_code"]]
    return body


def _presentation(values):
    return {
        "summary": {key: values[key] for key in _SUMMARY_DISPLAY_FIELDS if key in values},
        "cost_codes": {str(index): {key: value for key, value in fact.items() if key in _NOTE_FIELDS}
                       for index, fact in enumerate(values.get("financial_by_cost_code", []))
                       if any(key in fact for key in _NOTE_FIELDS)},
    }


async def _write_financial_page(cur, org_id, page, byte_limit):
    from .read_models import ReadModelUnavailable

    seal_rows, version_rows = [], []
    used = 0
    for entry, write_version, expected_size in page:
        proof, digest = entry.get("input_proof"), entry.get("input_hash")
        body = None
        if proof is not None or digest is not None:
            if not isinstance(proof, dict):
                raise RuntimeError("financial publication seal is invalid")
            encoded = json.dumps(proof, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), allow_nan=False).encode("utf-8")
            if hashlib.sha256(encoded).hexdigest() != digest or expected_size not in (None, len(encoded)):
                raise RuntimeError("financial publication seal is invalid")
            used += len(encoded)
            if byte_limit is not None and used > byte_limit:
                raise ReadModelUnavailable("financial input proofs exceed the bounded publication capacity")
            body = Jsonb(proof, dumps=lambda value, raw=encoded: raw)
            seal_rows.append((org_id, digest, body))
        if write_version:
            version_rows.append((org_id, entry["project_id"], entry["financial_revision"],
                                 Jsonb(_financial_body(entry["values"])), body, digest, entry["financial_hash"]))
    await _insert_batches(cur, "insert into business_project_financial_seals(org_id,input_hash,input_proof) values{values} "
        "on conflict(org_id,input_hash) do nothing", seal_rows, 3)
    await _insert_batches(cur, "insert into business_project_financial_versions "
        "(org_id,project_id,financial_revision,values,input_proof,input_hash,content_hash) values{values}", version_rows, 7)


async def _insert_batches(cur, query, rows, width):
    template = "(" + ",".join(["%s"] * width) + ")"
    for start in range(0, len(rows), 100):
        await execute_values(cur, query, rows[start:start + 100], template=template)
